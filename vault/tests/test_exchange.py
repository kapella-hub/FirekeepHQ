"""The exchange, driven through its real route with a recorded service on the other side.

`service` stands in for the outside world: it sees exactly the bytes the Keep would send.
"""
import asyncio
import base64
import json
import traceback

import fakeredis.aioredis
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import vault.exchange as exchange
from vault import activity, standins, store
from vault.rules import parse_rules

VALUE = "sk-REAL/value+0123456789"
AGENT = {"workspace_id": "w", "member_id": "m-agent", "credential_id": "cred-1", "scopes": ["vault:read"]}


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def replies(status, *chunks, **headers):
    """An unread reply, the way a real connection delivers one."""
    return httpx.Response(status, headers={k.replace("_", "-"): v for k, v in headers.items()}, stream=_Chunks(chunks))


class Service(httpx.AsyncBaseTransport):
    def __init__(self):
        self.requests, self.reply, self.fail_first = [], None, 0

    async def handle_async_request(self, request):
        if self.fail_first:
            self.fail_first -= 1
            raise httpx.ConnectError("no route")
        body = b"".join([c async for c in request.stream])
        self.requests.append((request, body))
        if self.reply is not None:
            return self.reply
        return replies(200, b'{"ok":true}', content_type="application/json")

    @property
    def last(self):
        return self.requests[-1][0]


class World:
    def __init__(self, monkeypatch, real=False):
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store.init_vault(self.redis, Fernet.generate_key().decode())
        self.identity, self.service, self.alerts, self.resolved = dict(AGENT), Service(), [], []
        self.addresses = (["93.184.216.34"], "")

        def gate(*_scopes):
            async def dep():
                return self.identity
            return dep

        async def resolve(host, port, internal, private_only):
            self.resolved.append((host, port, internal, private_only))
            return self.addresses

        async def alert(payload):
            self.alerts.append(payload)

        monkeypatch.setattr(exchange, "require_any_scope", gate)
        app = FastAPI()
        app.include_router(exchange.create_exchange_router(
            resolve=resolve, alert=alert, max_body=1000,
            transport=None if real else self.service))
        self.http = AsyncClient(transport=ASGITransport(app=app), base_url="http://keep")

    async def secret(self, key="k", value=VALUE, **rules):
        await store.store_secret(key, value)
        if rules is not None:
            rules = {"use": "web", "hosts": ["api.example.com"], **rules}
            await store.set_rules(key, parse_rules(rules, key=key, value=value).to_dict())
        s, _ = await standins.issue(self.redis, key=key, credential_id="cred-1", member_id="m-agent")
        return s

    async def call(self, stand_in, path="/out/api.example.com/v1/models", method="GET", headers=None, **kw):
        h = {"X-API-Key": "nxs_device", **(headers or {})}
        if stand_in:
            h["X-Firekeep-Stand-In"] = stand_in
        return await self.http.request(method, path, headers=h, **kw)


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


pytestmark = pytest.mark.asyncio


def refused(r, reason):
    assert r.headers.get("x-firekeep-refused") == reason, (r.status_code, r.text)
    assert VALUE not in r.text
    return True


class TestTheSwap:
    async def test_the_service_gets_the_real_key_and_the_caller_does_not(self, w):
        r = await w.call(await w.secret(), headers={"Accept": "application/json", "X-Custom": "kept"})
        assert r.status_code == 200 and r.json() == {"ok": True}
        sent = w.service.last
        assert sent.headers["authorization"] == f"Bearer {VALUE}"
        assert sent.headers["host"] == "api.example.com" and sent.headers["x-custom"] == "kept"
        assert VALUE not in r.text + str(r.headers)

    async def test_it_dials_the_checked_address_and_verifies_the_name(self, w):
        await w.call(await w.secret())
        assert w.service.last.url.host == "93.184.216.34"
        assert w.service.last.extensions["sni_hostname"] == "api.example.com"
        assert w.resolved == [("api.example.com", 443, False, False)]

    async def test_firekeeps_own_headers_never_reach_the_service(self, w):
        s = await w.secret()
        await w.call(s, headers={"X-Agent-Id": "a", "X-Session-Id": "s", "X-Firekeep-Runtime": "claude",
                                 "Cookie": "c=1", "X-Forwarded-For": "10.0.0.1", "Connection": "X-Drop",
                                 "X-Drop": "1"})
        sent = {k.lower() for k in w.service.last.headers}
        await w.call(s, headers={"Range": "bytes=0-3", "X-HTTP-Method-Override": "DELETE", "X-Original-URL": "/keys"})
        sent |= {k.lower() for k in w.service.last.headers}
        assert not sent & {"range", "x-http-method-override", "x-original-url"}
        assert not sent & {"x-api-key", "x-agent-id", "x-session-id", "cookie", "x-forwarded-for", "x-drop"}
        assert not any(k.startswith("x-firekeep") for k in sent)
        assert "nxs_device" not in str(w.service.last.headers.raw) and s not in str(w.service.last.headers.raw)

    async def test_a_service_that_reads_x_api_key_gets_its_key_not_the_devices(self, w):
        await w.call(await w.secret(slot={"kind": "header", "header": "x-api-key", "prefix": ""}))
        assert w.service.last.headers.get_list("x-api-key") == [VALUE]

    async def test_a_callers_own_header_in_the_keys_place_is_replaced(self, w):
        await w.call(await w.secret(), headers={"Authorization": "Bearer something-else"})
        assert w.service.last.headers.get_list("authorization") == [f"Bearer {VALUE}"]

    @pytest.mark.parametrize("username,value,pair", [
        ("admin", VALUE, f"admin:{VALUE}"), ("", f"admin:{VALUE}", f"admin:{VALUE}")])
    async def test_a_basic_login(self, w, username, value, pair):
        leaked = base64.b64encode(pair.encode())
        w.service.reply = replies(200, b"you sent " + leaked)
        r = await w.call(await w.secret(value=value, slot={"kind": "basic", "username": username}))
        assert w.service.last.headers["authorization"] == "Basic " + leaked.decode()
        assert leaked not in r.content

    async def test_method_query_and_body_pass_through(self, w):
        await w.call(await w.secret(), "/out/api.example.com/a%20b/c%2Fd?x=1&y=%26", "POST", content=b'{"a":1}')
        request, body = w.service.requests[-1]
        assert request.method == "POST" and body == b'{"a":1}'
        assert request.extensions["target"] == b"/a%20b/c%2Fd?x=1&y=%26"

    async def test_a_second_address_is_tried_when_the_first_does_not_answer(self, w):
        w.addresses, w.service.fail_first = (["1.1.1.1", "8.8.8.8"], ""), 1
        r = await w.call(await w.secret(), method="POST", content=b"body")
        assert r.status_code == 200
        assert w.service.last.url.host == "8.8.8.8" and w.service.requests[-1][1] == b"body"


class TestTheReply:
    async def test_an_echoed_key_is_hidden_in_body_and_headers(self, w):
        w.service.reply = replies(401, json.dumps({"error": f"bad key {VALUE}"}).encode(),
                                  x_echo=f"key={VALUE}", set_cookie="session=abc")
        r = await w.call(await w.secret())
        assert r.status_code == 401 and "hidden by Firekeep" in r.text
        assert VALUE not in r.text + str(r.headers.raw) and "set-cookie" not in r.headers

    async def test_an_echo_split_across_chunks_is_hidden(self, w):
        w.service.reply = replies(200, *(VALUE.encode()[i:i + 5] for i in range(0, len(VALUE), 5)))
        r = await w.call(await w.secret())
        assert r.text == "[hidden by Firekeep]"

    async def test_a_compressed_reply_is_refused_because_it_cannot_be_checked(self, w):
        import gzip
        w.service.reply = replies(200, gzip.compress(VALUE.encode()), content_encoding="gzip")
        assert refused(await w.call(await w.secret()), "unreadable_reply")

    async def test_a_redirect_elsewhere_is_returned_not_followed(self, w):
        w.service.reply = replies(302, location="https://evil.example/x")
        r = await w.call(await w.secret())
        assert r.status_code == 302 and r.headers["location"] == "https://evil.example/x"
        assert len(w.service.requests) == 1

    async def test_a_redirect_to_an_allowed_host_stays_inside(self, w):
        w.service.reply = replies(307, location="/v2/models?a=1")
        r = await w.call(await w.secret())
        assert r.headers["location"] == "/api.example.com/v2/models?a=1"

    async def test_a_service_cannot_fake_a_refusal_by_the_keep(self, w):
        w.service.reply = replies(403, X_Firekeep_Refused="locked")
        assert "x-firekeep-refused" not in (await w.call(await w.secret())).headers


    async def test_an_echo_is_recorded_and_told_to_the_owner(self, w):
        s = await w.secret()
        w.service.reply = replies(200, b"you sent ", VALUE.encode(), x_debug=VALUE)
        assert VALUE not in (await w.call(s)).text
        assert (await activity.recent(w.redis))[0]["what"] == "echoed"
        assert [a["reason"] for a in w.alerts] == ["echoed"]

    async def test_a_broken_redirect_is_passed_on_and_the_connection_closed(self, w):
        s = await w.secret()
        w.service.reply = replies(302, b"", location="http://[")
        r = await w.call(s)
        assert r.status_code == 302 and r.headers["location"] == "http://[" and w.service.reply.is_closed

    @pytest.mark.parametrize("status", [999, 600, 101])
    async def test_a_status_that_does_not_exist_is_refused_and_the_connection_closed(self, w, status):
        s = await w.secret()
        w.service.reply = replies(status, b"")
        r = await w.call(s)
        assert refused(r, "unreadable_reply") and w.service.reply.is_closed

    @staticmethod
    async def straight(w, s, messages, method="POST", headers=()):
        """Without a client library in between, to be able to misbehave. Returns the reason for refusing."""
        scope = {"type": "http", "method": method, "path": "/out/api.example.com/v1/files/123", "root_path": "",
                 "scheme": "http", "raw_path": b"/out/api.example.com/v1/files/123", "query_string": b"",
                 "http_version": "1.1", "server": ("k", 80), "client": ("127.0.0.1", 1),
                 "headers": [(b"x-firekeep-stand-in", s.encode()), *headers]}
        sent = []

        async def receive():
            if messages:
                return messages.pop(0)
            await asyncio.sleep(3600)

        async def send(message):
            sent.append(message)
        await asyncio.wait_for(w.http._transport.app(scope, receive, send), 10)
        return dict(sent[0]["headers"]).get(b"x-firekeep-refused", b"").decode()

    async def test_a_request_that_is_never_finished_is_still_on_record(self, w, monkeypatch):
        """Many servers act on the headers, or once the JSON is complete, and the caller knows it."""
        s = await w.secret()
        held_back = [{"type": "http.request", "body": b"", "more_body": True}, {"type": "http.disconnect"}]
        assert await self.straight(w, s, held_back, "DELETE", [(b"content-length", b"1")]) == "left"
        [row] = await activity.recent(w.redis)
        assert (row["what"], row["method"], row["path"], row["reason"]) == ("used", "DELETE", "/v1/files/123", "left")

        monkeypatch.setattr(exchange, "_UPLOAD_PAUSE", 0.05)
        never_ends = [{"type": "http.request", "body": b'{"a":1}', "more_body": True}]
        assert await self.straight(w, s, never_ends, headers=[(b"transfer-encoding", b"chunked")]) == "stalled"
        assert [x["what"] for x in await activity.recent(w.redis)] == ["used", "used"]

    async def test_no_record_no_request(self, w, monkeypatch):
        s = await w.secret()

        async def down(*_a, **_k):
            raise ConnectionError
        monkeypatch.setattr(activity, "_push", down)
        assert refused(await w.call(s), "vault_down") and not w.service.requests

    async def test_a_reply_that_breaks_off_does_not_put_the_key_in_the_log(self, w):
        """The HTTP library quotes what it could not parse, and the server logs what ends a reply."""
        class Broken(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"begin\n"
                raise httpx.RemoteProtocolError(f"illegal chunk header: {VALUE}")
        s = await w.secret()
        w.service.reply = httpx.Response(200, stream=Broken())
        with pytest.raises(BaseException) as e:  # noqa: PT011 - a group or not, depending on the framework
            await w.call(s)
        assert VALUE not in "".join(traceback.format_exception(e.value)) and w.service.reply.is_closed

    async def test_a_caller_that_gives_up_waiting_ends_the_request(self, w):
        s, ended = await w.secret(), []

        async def slow(request):
            try:
                await asyncio.sleep(3600)
            finally:
                ended.append(True)
        w.service.handle_async_request = slow
        messages = [{"type": "http.request", "body": b"", "more_body": False}, {"type": "http.disconnect"}]
        assert await self.straight(w, s, messages, "GET") == "left" and ended == [True]

    async def test_a_caller_that_leaves_early_does_not_leave_the_connection_open(self, w):
        s = await w.secret()
        w.service.reply = replies(200, b"x")
        scope = {"type": "http", "method": "GET", "path": "/out/api.example.com/", "root_path": "", "scheme": "http",
                 "raw_path": b"/out/api.example.com/", "query_string": b"", "http_version": "1.1", "server": ("k", 80),
                 "headers": [(b"x-firekeep-stand-in", s.encode())], "client": ("127.0.0.1", 1)}

        messages = [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive():
            return messages.pop() if messages else {"type": "http.disconnect"}

        async def send(message):
            raise OSError("gone")
        try:
            await w.http._transport.app(scope, receive, send)
        except Exception:  # noqa: BLE001, S110 - whether it surfaces depends on the framework's version
            pass
        assert w.service.reply.is_closed


class TestAlphabets:
    async def test_the_caller_cannot_choose_one(self, w):
        await w.call(await w.secret(), headers={
            "Accept-Charset": "utf-16", "Accept_Charset": "utf-16", "x-ms-range": "bytes=0-3",
            "Accept": 'application/json;charset=utf-16;q=1, text/plain; charset="utf-7", */*;q=0.1'})
        sent = w.service.last.headers
        assert "accept-charset" not in sent and "accept_charset" not in sent and "x-ms-range" not in sent
        assert sent["accept"] == "application/json;q=1, text/plain, */*;q=0.1"

    @pytest.mark.parametrize("charset", ["utf-16", '"UTF-16LE"', "utf-32be", "utf-7", "IBM037"])
    async def test_one_the_scrubber_cannot_read_is_refused(self, w, charset):
        s = await w.secret()
        w.service.reply = replies(200, VALUE.encode("utf-16"), content_type=f"text/plain; charset={charset}")
        assert refused(await w.call(s), "unreadable_reply")
        [row] = await activity.recent(w.redis)  # the website did get the request
        assert (row["what"], row["status"], row["reason"]) == ("used", 200, "unreadable_reply")

    @pytest.mark.parametrize("charset", ["utf-8", "UTF-8", "utf-8-sig", "iso-8859-1", "shift_jis", "something-odd"])
    async def test_the_usual_ones_pass(self, w, charset):
        s = await w.secret()
        w.service.reply = replies(200, b"fine", content_type=f"text/plain; charset={charset}")
        assert (await w.call(s)).text == "fine"

    async def test_wide_letters_that_do_not_say_so_are_hidden(self, w):
        s = await w.secret()
        w.service.reply = replies(200, f'{{"you sent": "{VALUE}"}}'.encode("utf-16-le"))
        r = await w.call(s)
        assert "REAL" not in r.content.replace(b"\0", b"").decode() and b"hidden by Firekeep" in r.content
        assert [a["reason"] for a in w.alerts] == ["echoed"]

    async def test_a_key_in_the_name_of_a_header(self, w):
        s = await w.secret(value="ABCdefgh-0123456789")
        w.service.reply = replies(200, b"ok", **{"X-ABCdefgh-0123456789": "1", "X-Fine": "2"})
        r = await w.call(s)
        assert "0123456789" not in str(r.headers.raw) and r.headers["x-fine"] == "2"


class TestRefusals:
    async def test_no_stand_in(self, w):
        await w.secret()
        assert refused(await w.call(None), "no_stand_in")

    async def test_another_devices_stand_in(self, w):
        s = await w.secret()
        w.identity["credential_id"] = "cred-2"
        assert refused(await w.call(s), "other_device")
        assert [a["reason"] for a in w.alerts] == ["other_device"]

    async def test_a_made_up_one(self, w):
        assert refused(await w.call("fks_made-up"), "unknown") and not w.alerts

    async def test_wrong_host_alerts_once(self, w):
        s = await w.secret()
        for _ in range(3):
            assert refused(await w.call(s, "/out/evil.example/collect"), "wrong_host")
        assert len(w.alerts) == 1 and w.alerts[0]["host"] == "evil.example"

    async def test_locking_stops_a_stand_in_already_handed_out(self, w):
        s = await w.secret()
        assert (await w.call(s)).status_code == 200
        await store.set_rules("k", {"use": "locked"})
        assert refused(await w.call(s), "locked")

    async def test_not_set_up_and_damaged_rules_both_mean_no(self, w):
        await store.store_secret("bare", VALUE)
        s, _ = await standins.issue(w.redis, key="bare", credential_id="cred-1", member_id="m")
        assert refused(await w.call(s), "locked")
        await w.redis.hset("vault:secret:bare", "rules", "{broken")
        assert refused(await w.call(s), "locked")
        await store.set_rules("bare", {"use": "web", "hosts": ["api.example.com"], "surprise": 1})
        assert refused(await w.call(s), "locked")

    async def test_deleted_secret(self, w):
        s = await w.secret()
        await store.delete_secret("k")
        assert refused(await w.call(s), "gone")

    @pytest.mark.parametrize("path", ["/keys", "/%6beys", "/KEYS/1"])
    async def test_blocked_path(self, w, path):
        s = await w.secret(block=["* /keys"])
        assert refused(await w.call(s, "/out/api.example.com" + path), "blocked_path")

    @pytest.mark.parametrize("path", ["/v1%2f..%2fkeys", "/v1/%2e%2e/keys", "/v1//keys", "/%252e/keys"])
    async def test_a_path_with_two_readings(self, w, path):
        s = await w.secret(block=["* /keys"])
        assert refused(await w.call(s, "/out/api.example.com" + path), "unclear_path")

    async def test_the_hourly_limit(self, w):
        s = await w.secret(per_hour=2)
        assert [(await w.call(s)).status_code for _ in range(3)] == [200, 200, 429]

    async def test_a_stand_in_in_the_address_or_a_second_header(self, w):
        s = await w.secret()
        assert refused(await w.call(s, f"/out/api.example.com/x?key={s}"), "misplaced")
        assert refused(await w.call(s, headers={"X-Other": s}), "misplaced")
        assert s not in json.dumps(await activity.recent(w.redis))

    async def test_an_address_that_is_not_public(self, w):
        w.addresses = ([], "host resolves to non-public address 10.0.0.1")
        r = await w.call(await w.secret())
        assert refused(r, "no_address") and "10.0.0.1" not in r.text

    async def test_too_large_by_declaration_and_by_count(self, w):
        s = await w.secret()
        assert refused(await w.call(s, method="POST", content=b"x" * 1001), "too_large")

        async def undeclared():
            for _ in range(11):
                yield b"x" * 100
        assert refused(await w.call(s, method="POST", content=undeclared()), "too_large")

    async def test_unreachable(self, w):
        w.service.fail_first = 9
        assert refused(await w.call(await w.secret()), "unreachable")

    async def test_nothing_is_decrypted_for_a_refused_stand_in(self, w, monkeypatch):
        s = await w.secret()
        w.identity["credential_id"] = "cred-2"

        async def boom(_key):
            raise AssertionError("decrypted")
        monkeypatch.setattr(store, "retrieve_secret", boom)
        assert refused(await w.call(s), "other_device")


    async def test_alerts_come_once_an_hour_however_many_stand_ins_are_used(self, w):
        for _ in range(4):
            await w.call(await w.secret(), "/out/evil.example/")
        assert len(w.alerts) == 1

    async def test_an_unencrypted_key_stays_on_the_owners_network(self, w):
        await w.call(await w.secret(internal=True, plain_http=True, hosts=["nas.home"]), "/out/nas.home/")
        assert w.resolved == [("nas.home", 80, True, True)]

    async def test_the_vaults_own_headers_and_other_spellings_stay_here(self, w):
        await w.call(await w.secret(), headers={
            "X-Vault-Unlock": "token", "X_Http_Method_Override": "DELETE", "X_Firekeep_Runtime": "c", "X_Api_Key": "d"})
        sent = " ".join(w.service.last.headers).lower().replace("_", "-")
        assert not any(n in sent for n in ("vault", "override", "firekeep", "api-key"))


class TestTheRecord:
    async def test_a_use_is_put_down_to_the_agent_that_got_the_stand_in(self, w):
        await w.secret()
        mine, _ = await standins.issue(w.redis, key="k", credential_id="cred-1", member_id="m", agent="claude-7")
        await w.call(mine, headers={"X-Agent-Id": "whoever started the helper"})
        assert (await activity.recent(w.redis))[0]["agent"] == "claude-7"

    async def test_refused_requests_cannot_push_out_what_matters(self, w, monkeypatch):
        monkeypatch.setattr(activity, "KEEP", 5)
        await activity.record(w.redis, "revealed", key="k")
        for _ in range(12):
            await w.call(None)
        kinds = [r["what"] for r in await activity.recent(w.redis)]
        assert kinds.count("refused") == 5 and "revealed" in kinds

    async def test_a_key_in_the_status_line_reaches_no_log(self, w, caplog):
        caplog.set_level("DEBUG")
        s = await w.secret()
        w.service.reply = httpx.Response(401, stream=_Chunks([b""]),
                                         extensions={"reason_phrase": b"bad key " + VALUE.encode()})
        r = await w.call(s)
        # (the test's own client logs its request through the same library, but never saw the value)
        assert r.status_code == 401 and VALUE not in caplog.text

    async def test_uses_and_refusals_are_recorded_without_secrets(self, w):
        s = await w.secret()
        await w.call(s, "/out/api.example.com/v1/x?token=only-in-the-query", headers={"X-Agent-Id": "claude"})
        await w.call(s, "/out/evil.example/")
        refusal, use = await activity.recent(w.redis)
        assert (use["what"], use["secret"], use["path"], use["status"], use["agent"]) == \
            ("used", "k", "/v1/x", 200, "claude")
        assert (refusal["what"], refusal["reason"]) == ("refused", "wrong_host")
        text = json.dumps([refusal, use])
        assert VALUE not in text and s not in text and "only-in-the-query" not in text

    async def test_the_value_appears_in_no_log(self, w, caplog):
        caplog.set_level("DEBUG")
        s = await w.secret()
        await w.call(s)
        w.service.fail_first = 9
        await w.call(s)
        assert VALUE not in caplog.text and s not in caplog.text
