"""Who can get a real value out of the vault, and every way round that we know of.

Real keys, the real scope gate, the real routes. `device` is what an agent holds; `dash` is the key
nginx adds for anyone with the dashboard's login. Neither is a person.
"""
import json

import fakeredis.aioredis
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from auth import keys as auth_keys
from auth.keys import ENROLLABLE_SCOPES
from vault import human, raw_reads, store
from vault.api import create_vault_router

VALUE = "sk-REAL-0123456789"
PW = "correct horse battery"
WEB = {"use": "web", "hosts": ["api.example.com"]}

pytestmark = pytest.mark.asyncio


class World:
    async def start(self):
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.alerts = []
        await auth_keys.init_auth(self.redis, enabled=True)
        store.init_vault(self.redis, Fernet.generate_key().decode())
        self.device = (await self._key("laptop", sorted(ENROLLABLE_SCOPES)))
        self.other = (await self._key("desktop", sorted(ENROLLABLE_SCOPES)))
        self.dash = (await self._key("dashboard", ["*"]))

        async def alert(payload):
            self.alerts.append(payload)

        app = FastAPI()
        app.include_router(create_vault_router(alert=alert))
        self.http = AsyncClient(transport=ASGITransport(app=app), base_url="http://keep")
        return self

    async def _key(self, name, scopes):
        return await auth_keys.create_key(name, scopes)

    async def call(self, who, method, path, unlock=None, **kw):
        headers = {"X-API-Key": who["api_key"]}
        if unlock:
            headers["X-Vault-Unlock"] = unlock
        return await self.http.request(method, "/vault" + path, headers=headers, **kw)

    async def unlock(self, who=None):
        r = await self.call(who or self.dash, "POST", "/unlock", json={"password": PW})
        return r.json()["token"]

    async def old_install(self, *names):
        for name in names:
            await store.store_secret(name, VALUE)
        await raw_reads.decide_once(self.redis)


@pytest_asyncio.fixture
async def w():
    yield await World().start()
    await auth_keys.init_auth(None, enabled=False)
    store._redis = store._fernet = None


@pytest_asyncio.fixture
async def protected(w):
    """A new install with a password and one web key set up."""
    await raw_reads.decide_once(w.redis)
    await human.set_from_host(w.redis, PW)
    r = await w.call(w.dash, "POST", "/secrets", await w.unlock(),
                     json={"key": "k", "value": VALUE, "rules": WEB})
    assert r.status_code == 200 and r.json()["status"] == "protected"
    return w


class TestAgentsGetNoValue:
    async def test_neither_a_device_nor_the_dashboards_key(self, protected):
        w = protected
        for who, status in ((w.device, 403), (w.dash, 403)):
            r = await w.call(who, "GET", "/secrets/k")
            assert r.status_code == status and VALUE not in r.text
        assert "stand-in" in (await w.call(w.device, "GET", "/secrets/k")).json()["detail"]

    async def test_a_person_can_and_it_is_recorded(self, protected):
        w = protected
        r = await w.call(w.dash, "GET", "/secrets/k", await w.unlock())
        assert r.json()["value"] == VALUE
        rows = (await w.call(w.dash, "GET", "/activity")).json()["activity"]
        assert rows[0]["what"] == "revealed" and rows[0]["secret"] == "k"

    async def test_no_record_no_value(self, protected, monkeypatch):
        w = protected
        token = await w.unlock()
        monkeypatch.setattr(w.redis, "pipeline", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("down")))
        r = await w.call(w.dash, "GET", "/secrets/k", token)
        assert r.status_code == 503 and VALUE not in r.text

    async def test_an_unlock_belongs_to_the_credential_that_asked(self, protected):
        w = protected
        second = await w._key("another admin", ["admin"])
        r = await w.call(second, "GET", "/secrets/k", await w.unlock())
        assert r.status_code == 403 and VALUE not in r.text

    async def test_a_device_cannot_unlock_even_with_the_password(self, protected):
        assert (await protected.call(protected.device, "POST", "/unlock", json={"password": PW})).status_code == 403

    async def test_no_answer_but_the_reveal_contains_the_value(self, protected):
        w = protected
        token = await w.unlock()
        seen = []
        for who in (w.device, w.dash):
            for method, path, body in (
                ("GET", "/secrets", None), ("GET", "/status", None), ("GET", "/standins", None),
                ("GET", "/requests", None), ("GET", "/activity", None), ("GET", "/presets", None),
                ("POST", "/standins", {"key": "k"}), ("PUT", "/secrets/k/rules", WEB),
                ("PUT", "/secrets/k/rules", {"use": "nonsense"}), ("POST", "/requests", {"key": "k"}),
                ("POST", "/secrets", {"key": "k", "value": VALUE, "rules": {"use": "web"}}),
            ):
                kw = {"json": body} if body is not None else {}
                seen.append((await w.call(who, method, path, token, **kw)).text)
        assert VALUE not in "".join(seen)


class TestSwitchingOver:
    async def test_a_new_install_starts_closed(self, w):
        await raw_reads.decide_once(w.redis)
        await w.call(w.dash, "POST", "/secrets", json={"key": "k", "value": VALUE})
        assert (await w.call(w.device, "GET", "/secrets/k")).status_code == 403
        r = await w.call(w.dash, "GET", "/secrets/k")
        assert r.status_code == 409 and "firekeep-admin vault-password" in r.json()["detail"]

    async def test_an_old_install_reads_as_before_until_closed(self, w):
        await w.old_install("k")
        assert (await w.call(w.device, "GET", "/secrets/k")).json()["value"] == VALUE
        assert (await w.call(w.dash, "GET", "/secrets/k")).json()["value"] == VALUE
        assert (await w.call(w.dash, "POST", "/raw-reads", json={"closed": True})).status_code == 409
        await human.set_from_host(w.redis, PW)
        assert (await w.call(w.dash, "POST", "/raw-reads", json={"closed": True})).status_code == 200
        assert (await w.call(w.device, "GET", "/secrets/k")).status_code == 403

    async def test_a_restart_does_not_change_the_decision(self, w):
        await w.old_install("k")
        await raw_reads.put(w.redis, closed=True)
        assert await raw_reads.decide_once(w.redis) is True

    async def test_only_a_person_reopens(self, protected):
        w = protected
        assert (await w.call(w.dash, "POST", "/raw-reads", json={"closed": False})).status_code == 403
        assert (await w.call(w.dash, "POST", "/raw-reads", await w.unlock(), json={"closed": False})).status_code == 200
        assert (await w.call(w.device, "GET", "/secrets/k")).status_code == 403, "set up means protected regardless"

    async def test_locking_one_secret_works_at_once_and_without_a_password(self, w):
        await w.old_install("wallet", "other")
        r = await w.call(w.dash, "PUT", "/secrets/wallet/rules", json={"use": "locked"})
        assert r.status_code == 200 and r.json()["status"] == "locked"
        assert (await w.call(w.device, "GET", "/secrets/wallet")).status_code == 403
        assert (await w.call(w.device, "GET", "/secrets/other")).status_code == 200


class TestWaysRound:
    async def test_the_dashboards_key_cannot_open_a_secret_up(self, protected):
        w = protected
        for rules in ({"use": "raw"}, {"use": "web", "hosts": ["evil.example"]}):
            assert (await w.call(w.dash, "PUT", "/secrets/k/rules", json=rules)).status_code == 403
            r = await w.call(w.dash, "POST", "/secrets", json={"key": "k", "value": "x" * 9, "rules": rules})
            assert r.status_code == 403
            r = await w.call(w.dash, "POST", "/secrets", json={"key": "new", "value": "x" * 9, "rules": rules})
            assert r.status_code == 403
        assert (await store.retrieve_secret("k"))["rules"]["hosts"] == ["api.example.com"]

    async def test_replacing_a_value_needs_a_person_and_keeps_the_rules(self, protected):
        w = protected
        body = {"key": "k", "value": "sk-ROTATED-01234"}
        assert (await w.call(w.dash, "POST", "/secrets", json=body)).status_code == 403
        assert (await w.call(w.dash, "POST", "/secrets", await w.unlock(), json=body)).status_code == 200
        stored = await store.retrieve_secret("k")
        assert stored["value"] == "sk-ROTATED-01234" and stored["rules"]["hosts"] == ["api.example.com"]

    async def test_a_device_changes_nothing(self, protected):
        w = protected
        for method, path, body in (("PUT", "/secrets/k/rules", {"use": "raw"}), ("POST", "/raw-reads", {"closed": False}),
                                   ("POST", "/password", {"old": PW, "new": PW * 2}), ("GET", "/activity", None),
                                   ("GET", "/standins", None), ("GET", "/status", None), ("GET", "/requests", None)):
            kw = {"json": body} if body is not None else {}
            assert (await w.call(w.device, method, path, await w.unlock(), **kw)).status_code == 403, path

    async def test_an_ordinary_secret_cannot_be_saved_under_a_connectors_name(self, w):
        """An agent asks for `maildex.openai`; the owner pastes the key; any of their devices reads it."""
        r = await w.call(w.device, "POST", "/requests", json={"key": "maildex.openai"})
        assert r.status_code == 400
        r = await w.call(w.dash, "POST", "/secrets", json={"key": "maildex.openai", "value": VALUE})
        assert r.status_code == 400 and "reserved" in r.json()["detail"]

    async def test_a_mail_password_opens_for_its_device_but_not_for_the_dashboards_key(self, protected):
        w = protected
        await w.call(w.device, "POST", "/secrets", json={"key": "maildex.a", "value": "mail-pass"})
        assert (await w.call(w.device, "GET", "/secrets/maildex.a")).json()["value"] == "mail-pass"
        r = await w.call(w.dash, "GET", "/secrets/maildex.a")
        assert r.status_code == 403 and "mail-pass" not in r.text

    async def test_guessing_the_password_locks_out_and_alerts(self, protected):
        w = protected
        codes, alerts = [], []
        for _ in range(7):
            codes.append((await w.call(w.dash, "POST", "/unlock", json={"password": "guess guess"})).status_code)
            alerts.append(len(w.alerts))
        assert codes == [403] * 5 + [429] * 2 and alerts == [0, 0, 0, 0, 1, 1, 1]
        assert w.alerts[0]["reason"] == "wrong_vault_passwords"
        # And the lockout must not stop the owner closing a secret that is being misused.
        assert (await w.call(w.dash, "PUT", "/secrets/k/rules", json={"use": "locked"})).status_code == 200


    async def test_guessing_slowly_is_noticed_too(self, protected):
        """Four tries, wait until they are forgotten, four more. The owner unlocking in between changes nothing."""
        w = protected
        for n in range(20):
            if n % 4 == 0:
                await w.unlock()
            await w.call(w.dash, "POST", "/unlock", json={"password": "guess guess"})
            assert len(w.alerts) == (n == 19)

    async def test_deleting_is_no_way_to_replace_a_value(self, protected):
        w = protected
        r = await w.call(w.dash, "DELETE", "/secrets/k")
        assert r.status_code == 403 and r.headers["x-firekeep-vault"] == "locked"
        assert (await store.retrieve_secret("k"))["value"] == VALUE
        assert (await w.call(w.dash, "DELETE", "/secrets/nothing")).status_code == 404
        assert (await w.call(w.dash, "DELETE", "/secrets/k", await w.unlock())).status_code == 200
        row = (await w.call(w.dash, "GET", "/activity?key=k")).json()["activity"][0]
        assert row["what"] == "deleted" and row["credential_id"] == w.dash["credential_id"]

    async def test_a_teammates_mail_password_is_not_given_away_by_asking_for_a_stand_in(self, protected):
        w = protected
        await store.store_secret("maildex.a", "mail-pass", created_by="someone-else")
        there = await w.call(w.device, "POST", "/standins", json={"key": "maildex.a"})
        absent = await w.call(w.device, "POST", "/standins", json={"key": "maildex.b"})
        assert there.status_code == absent.status_code == 404

    async def test_guessing_through_the_change_form_is_no_quieter(self, protected):
        w = protected
        for _ in range(7):
            await w.call(w.dash, "POST", "/password", json={"old": "wrong", "new": "another long one"})
        kinds = [r["what"] for r in (await w.call(w.dash, "GET", "/activity")).json()["activity"]]
        assert kinds.count("unlock_failed") == 5 and kinds.count("unlock_locked_out") == 2 and len(w.alerts) == 1

    async def test_adding_a_name_that_is_taken_changes_nothing(self, protected):
        w = protected
        r = await w.call(w.dash, "POST", "/secrets", await w.unlock(),
                         json={"key": "k", "value": "another-value-entirely", "rules": {"use": "locked"}, "only_new": True})
        assert r.status_code == 409 and r.headers["x-firekeep-vault"] == "exists"
        assert (await store.retrieve_secret("k"))["value"] == VALUE

    async def test_a_locked_secret_stays_shut_on_an_old_install(self, w):
        await w.old_install("wallet", "other")
        assert (await w.call(w.dash, "PUT", "/secrets/wallet/rules", json={"use": "locked"})).status_code == 200
        r = await w.call(w.dash, "GET", "/secrets/wallet")
        assert r.status_code == 409 and VALUE not in r.text
        assert (await w.call(w.dash, "GET", "/secrets/other")).json()["value"] == VALUE

    async def test_a_value_short_enough_to_guess_comes_with_a_warning(self, protected):
        w = protected
        token = await w.unlock()
        for value, warned in (("hunter2hunter2", True), (VALUE, False)):
            await w.call(w.dash, "POST", "/secrets", token, json={"key": "p", "value": value})
            r = await w.call(w.dash, "PUT", "/secrets/p/rules", token, json=WEB)
            assert r.status_code == 200 and bool(r.json()["warning"]) is warned


class TestStandInRoutes:
    async def test_a_device_gets_one_for_itself(self, protected):
        w = protected
        r = await w.call(w.device, "POST", "/standins", json={"key": "k"})
        assert r.status_code == 200 and r.json()["stand_in"].startswith("fks_") and r.json()["hosts"] == ["api.example.com"]

    async def test_long_or_for_another_device_takes_a_person(self, protected):
        w = protected
        day90 = 90 * 86400
        other = w.other["credential_id"]
        for body in ({"key": "k", "seconds": day90}, {"key": "k", "credential_id": other}):
            assert (await w.call(w.device, "POST", "/standins", json=body)).status_code == 403
            assert (await w.call(w.dash, "POST", "/standins", json=body)).status_code == 403
        r = await w.call(w.dash, "POST", "/standins", await w.unlock(),
                         json={"key": "k", "seconds": day90, "credential_id": other})
        assert r.status_code == 200
        [row] = (await w.call(w.dash, "GET", "/standins")).json()["stand_ins"]
        assert row["credential_id"] == other and row["id"] == r.json()["id"] and "stand_in" not in row
        assert (await w.call(w.dash, "DELETE", f"/standins/{row['id']}")).status_code == 200
        assert (await w.call(w.dash, "GET", "/standins")).json()["stand_ins"] == []

    async def test_none_for_a_device_that_does_not_exist(self, protected):
        r = await protected.call(protected.dash, "POST", "/standins", await protected.unlock(),
                                 json={"key": "k", "credential_id": "nope"})
        assert r.status_code == 404

    async def test_a_cancel_must_name_exactly_one(self, protected):
        await protected.call(protected.device, "POST", "/standins", json={"key": "k"})
        for short in ("*", "a", "************"):
            assert (await protected.call(protected.dash, "DELETE", f"/standins/{short}")).status_code == 404

    async def test_locked_and_not_set_up_say_which(self, w):
        await w.old_install("bare", "shut")
        await store.set_rules("shut", {"use": "locked"})
        assert (await w.call(w.device, "POST", "/standins", json={"key": "bare"})).status_code == 409
        assert (await w.call(w.device, "POST", "/standins", json={"key": "shut"})).status_code == 403
        assert (await w.call(w.device, "POST", "/standins", json={"key": "none"})).status_code == 404


class TestAskingForASecret:
    async def test_the_note_is_a_claim_and_goes_when_answered(self, protected):
        w = protected
        r = await w.call(w.device, "POST", "/requests",
                         json={"key": "new-key", "reason": "to\nsend mail", "host": "api.evil.example"})
        assert r.status_code == 200
        [note] = (await w.call(w.dash, "GET", "/requests")).json()["requests"]
        assert note["claimed_host"] == "api.evil.example" and note["reason"] == "tosend mail" and "host" not in note
        await w.call(w.dash, "POST", "/secrets", json={"key": "new-key", "value": VALUE})
        assert (await w.call(w.dash, "GET", "/requests")).json()["requests"] == []

    async def test_a_loop_cannot_fill_the_list(self, protected):
        codes = {(await protected.call(protected.device, "POST", "/requests", json={"key": f"k{i}"})).status_code
                 for i in range(60)}
        assert codes == {200, 400}
        assert len((await protected.call(protected.dash, "GET", "/requests")).json()["requests"]) == 50


async def test_listing_says_how_each_is_protected(w):
    await w.old_install("a", "b", "c")
    await store.set_rules("b", {"use": "locked"})
    await store.set_rules("c", {"use": "raw"})
    rows = (await w.call(w.device, "GET", "/secrets")).json()["secrets"]
    assert {r["key"]: r["status"] for r in rows} == {"a": "not_set_up", "b": "locked", "c": "readable"}
    assert VALUE not in json.dumps(rows)
