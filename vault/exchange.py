"""The exchange: a request carrying a stand-in goes out carrying the real key.

This is the only place where a configured secret's value leaves the vault for an agent's benefit,
and it goes to one of the hosts its owner named, never back to the caller. Order matters below: every
check that can refuse runs before the value is put into a request.

Mounted on Cortex behind the ordinary key check. NEVER add /out to an auth skip list: the caller's
own credential is what a stand-in is tied to.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import functools
import logging
import re
import ssl
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import certifi
import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect

from auth.middleware import require_any_scope
from vault import activity, standins, store
from vault.rules import METHODS, Rules, RulesError, check_request, normal_host, parse_rules
from vault.scrub import Scrubber

logger = logging.getLogger(__name__)

PREFIX = "/out/"
STAND_IN_HEADER = "x-firekeep-stand-in"
_USES = "vault:uses:"
_UPLOAD_PAUSE = 60  # seconds the caller may leave between two pieces of a request

# host, port, may be internal, must be internal -> (addresses to dial, reason when there are none)
Resolve = Callable[[str, int, bool, bool], Awaitable[tuple[list[str], str]]]
Alert = Callable[[dict], Awaitable[None]]

_HOP_BY_HOP = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization", b"proxy-connection",
    b"te", b"trailer", b"transfer-encoding", b"upgrade",
}
# The caller's own Firekeep identity, and anything that says where the request came from.
_NEVER_SENT = _HOP_BY_HOP | {
    b"host", b"x-api-key", b"x-agent-id", b"x-session-id", b"x-request-id", b"cookie", b"accept-encoding",
    b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto", b"x-real-ip", b"via",
    b"origin", b"referer", b"expect",
    # A part of a reply never matches the whole key, so an echo could be collected in pieces.
    b"range", b"if-range", b"x-ms-range",
    # The caller must not pick an alphabet the scrubber cannot read.
    b"accept-charset",
    # Some services act on these instead of the method and path that were checked.
    b"x-http-method-override", b"x-http-method", b"x-method-override", b"x-original-url", b"x-rewrite-url",
    b"x-original-uri", b"x-forwarded-uri", b"x-forwarded-method", b"x-forwarded-prefix",
}
# date and server: ours are added on the way out, and two of each confuses some clients.
_NEVER_RETURNED = _HOP_BY_HOP | {b"set-cookie", b"content-length", b"content-encoding", b"alt-svc", b"date", b"server"}

_SAYS = {
    "no_stand_in": (400, "This request carries no stand-in key. Get one with vault_retrieve and put it where the "
                         "real key would go."),
    "misplaced": (400, "The stand-in belongs in the place the real key would go, not in the address or in a "
                       "second header."),
    "unknown": (401, "This stand-in is not known. Ask for a new one with vault_retrieve."),
    "expired": (401, "This stand-in has expired. Ask for a new one with vault_retrieve."),
    "other_device": (403, "This stand-in was issued to another device. Ask for one here with vault_retrieve."),
    "gone": (404, "The secret behind this stand-in no longer exists."),
    "locked": (403, "The owner has not allowed agents to use this secret."),
    "wrong_host": (403, "This key is not for that website. The owner decides which ones, in the dashboard."),
    "method": (405, "That kind of request is not supported."),
    "blocked_path": (403, "The owner does not allow this key to be used for that."),
    "unclear_path": (400, "This address could be read in two ways, so it was not sent. Write it plainly."),
    "over_limit": (429, "This key has reached its hourly limit."),
    "too_large": (413, "The request is larger than the Keep passes on."),
    "no_address": (502, "That website's address could not be used from the Keep."),
    "unreadable_reply": (502, "The website sent a reply the Keep could not check for the key: compressed although it "
                              "was asked not to, in an unusual alphabet, or not valid."),
    "unreachable": (502, "The Keep could not reach that website."),
    "stalled": (408, "The rest of the request did not arrive, so it was given up."),
    "left": (400, "The caller went away before there was an answer."),
    "bad_certificate": (502, "That website could not prove it is who it says it is (its certificate did not check "
                             "out), so the key was not sent."),
    "vault_down": (503, "The vault is not available."),
}
# httpx logs each reply's status line, and httpcore its headers when debugging. A website can put the key
# in either, before anything here has looked at it, so neither may write about the exchange's requests.
_sending: contextvars.ContextVar[bool] = contextvars.ContextVar("firekeep_exchange_sending", default=False)


def _not_ours(record: logging.LogRecord) -> bool:
    return not _sending.get()


for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy"):
    logging.getLogger(_name).addFilter(_not_ours)

_WORTH_AN_ALERT = frozenset({"other_device", "locked", "wrong_host", "blocked_path", "unclear_path",
                             "bad_certificate"})


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _TooLarge(Exception):
    pass


class _Stalled(Exception):
    pass


class _BrokeOff(Exception):
    """The website's reply ended badly. Raised so that the caller's connection breaks off as well."""


def rules_of(secret: dict) -> Rules | None:
    """The secret's rules, or None when it has not been set up. Unreadable rules mean locked."""
    if not secret.get("rules"):
        return None
    try:
        return parse_rules(secret["rules"], key=secret["key"], value=secret["value"])
    except RulesError as exc:
        logger.error("rules for %s cannot be read, treating it as locked: %s", secret["key"], exc)
        return Rules(use="locked")


def _slot_header(rules: Rules, value: str) -> tuple[bytes, bytes, list[str]]:
    """The header to write, and any further text that must be hidden from the reply."""
    if rules.slot["kind"] == "basic":
        pair = f"{rules.slot['username']}:{value}" if rules.slot["username"] else value
        return b"Authorization", b"Basic " + base64.b64encode(pair.encode()), [pair]
    return rules.slot["header"].encode(), (rules.slot["prefix"] + value).encode(), []


def _outgoing_headers(raw: list[tuple[bytes, bytes]], slot_name: bytes) -> list[tuple[bytes, bytes]]:
    # A client may name further hop-by-hop headers in Connection; those are not for the service.
    named = {part.strip().lower() for k, v in raw if k.lower() == b"connection" for part in v.split(b",")}
    kept = []
    for name, value in raw:
        # Many servers read "_" and "-" as the same.
        low = name.lower().replace(b"_", b"-")
        if (low in _NEVER_SENT or name.lower() in named or low.startswith((b"x-firekeep-", b"x-vault-"))
                or low == slot_name.lower().replace(b"_", b"-")):
            continue
        if standins.PREFIX.encode() in value:
            raise _Refused("misplaced")
        if low == b"accept":
            value = re.sub(rb";\s*charset\s*=\s*(\"[^\"]*\"|[^;,\s]*)", b"", value, flags=re.IGNORECASE)
        kept.append((name, value))
    return kept


def _readable(reply: httpx.Response) -> bool:
    """Can the scrubber read it: not compressed, and in an alphabet that writes a key as we do."""
    if reply.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
        return False
    letters = b"AZaz09+/=-_."
    for charset in re.findall(r"charset\s*=\s*[\"']?([\w.:-]+)", reply.headers.get("content-type", ""), re.IGNORECASE):
        try:
            if letters.decode(charset) != letters.decode():
                return False
        except LookupError:
            pass  # a name nobody knows; every alphabet in real use is known
        except UnicodeError:
            return False
    return 200 <= reply.status_code <= 599


def _location(value: str, host: str, target: str, rules: Rules) -> str:
    """Keep a redirect inside the exchange when it stays on an allowed host, else leave it be."""
    try:
        absolute = urlsplit(urljoin(f"https://{host}{target}", value))
        there = normal_host(absolute.netloc)
    except ValueError:  # RulesError is one
        return value
    if absolute.scheme not in ("https", "http") or there not in rules.hosts:
        return value
    return f"/{there}{absolute.path or '/'}" + (f"?{absolute.query}" if absolute.query else "")


async def _count_use(redis, key: str, per_hour: int) -> None:
    name = f"{_USES}{key}:{int(time.time() // 3600)}"
    used = await redis.incr(name)
    if used == 1:
        await redis.expire(name, 3700)
    if used > per_hour:
        raise _Refused("over_limit")


@functools.lru_cache(maxsize=1)
def _trusted() -> ssl.SSLContext:
    """The system's certificates, which is where an owner adds their company's own, plus the bundled public ones."""
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


class _PassedOn(StreamingResponse):
    """Closes the connection to the website however this ends. A caller that is gone before the first
    byte never starts the body, so cleaning up inside the body is not enough."""

    def __init__(self, content, status_code: int, close: Callable[[], Awaitable[None]]) -> None:
        super().__init__(content, status_code=status_code)
        self._close = close

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._close()


def create_exchange_router(*, resolve: Resolve, alert: Alert | None = None, max_body: int = 50 * 1024 * 1024,
                           transport: httpx.AsyncBaseTransport | None = None) -> APIRouter:
    router = APIRouter(tags=["vault"])

    def client() -> httpx.AsyncClient:
        # One client per request and no kept-alive connections, on purpose. Connections are dialled by
        # address, and two services behind one address (any CDN) would otherwise share a connection
        # whose certificate was checked for the other one.
        return httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(verify=_trusted(), trust_env=False),
            follow_redirects=False, trust_env=False,
            timeout=httpx.Timeout(600.0, connect=10.0),
        )

    async def tell(redis, reason: str, identity: dict, *, key: str, host: str) -> None:
        if alert is None:
            return
        try:
            # Not per stand-in: an agent can have as many of those as it likes.
            if await activity.first_this_hour(redis, key, identity.get("credential_id") or "", reason):
                await alert({"secret": key, "reason": reason, "host": host[:253],
                             "member_id": identity.get("member_id"), "credential_id": identity.get("credential_id"),
                             "workspace_id": identity.get("workspace_id")})
        except Exception as exc:  # noqa: BLE001 - an alert must never turn an answer into an error
            logger.warning("vault alert not sent: %s", type(exc).__name__)

    async def refuse(reason: str, request: Request, identity: dict, *, key: str = "", host: str = "",
                     path: str = "", agent: str = "", entry: str = "", answered: int | None = None,
                     **_) -> JSONResponse:
        status, text = _SAYS[reason]
        redis = store.redis_client()
        if redis is not None:
            if entry:  # already recorded as a use, which is the more important half
                await activity.outcome(redis, entry, key=key, reason=reason, status=answered)
            else:
                await activity.record(redis, "refused", key=key, identity=identity, reason=reason, host=host,
                                      method=request.method, path=path, agent=agent)
            if reason in _WORTH_AN_ALERT:
                await tell(redis, reason, identity, key=key, host=host)
        return JSONResponse({"detail": text, "refused_by": "firekeep", "reason": reason},
                            status_code=status, headers={"X-Firekeep-Refused": reason})

    @router.api_route(PREFIX + "{host}", methods=sorted(METHODS), include_in_schema=False)
    @router.api_route(PREFIX + "{host}/{path:path}", methods=sorted(METHODS), include_in_schema=False)
    async def exchange(request: Request, identity: dict = Depends(require_any_scope("vault:read", "admin"))):
        redis = store.redis_client()
        # The path exactly as sent. The framework's decoded copy would hide the encoded forms the
        # rules have to see.
        raw_path = (request.scope.get("raw_path") or request.scope["path"].encode()).split(b"?", 1)[0]
        host, _, rest = raw_path.decode("latin-1")[len(PREFIX):].partition("/")
        path = "/" + rest
        query = request.scope.get("query_string", b"")
        # `agent` is whoever the stand-in was given to. One helper on the device serves every agent there.
        seen = {"host": host, "path": path, "stand_in": request.headers.get(STAND_IN_HEADER, ""),
                "agent": request.headers.get("x-agent-id", "")}
        key = ""
        http = None
        try:
            if redis is None:
                raise _Refused("vault_down")
            if not seen["stand_in"]:
                raise _Refused("no_stand_in")
            if standins.PREFIX.encode() in raw_path + query:
                seen["path"] = ""
                raise _Refused("misplaced")
            try:
                record = await standins.resolve(redis, seen["stand_in"], identity.get("credential_id") or "")
            except standins.StandInError as exc:
                key = (exc.known or {}).get("secret", "")
                raise _Refused(exc.reason) from None
            key = record["secret"]
            seen["agent"] = record.get("agent") or seen["agent"]
            secret = await store.retrieve_secret(key)
            if secret is None:
                raise _Refused("gone")
            rules = rules_of(secret)
            reason = "locked" if rules is None else check_request(rules, host, request.method, path)
            if reason:
                raise _Refused(reason)
            host = seen["host"] = normal_host(host)
            length = request.headers.get("content-length", "")
            if length.isdigit() and int(length) > max_body:
                raise _Refused("too_large")
            slot_name, slot_value, pairs = _slot_header(rules, secret["value"])
            headers = _outgoing_headers(request.headers.raw, slot_name)
            await _count_use(redis, key, rules.per_hour)

            name, _, port_text = host.partition(":")
            scheme = "http" if rules.plain_http else "https"
            port = int(port_text) if port_text else (80 if rules.plain_http else 443)
            addresses, why = await resolve(name, port, rules.internal, rules.plain_http)
            if not addresses:
                logger.warning("exchange: %s not dialled: %s", name, why)
                raise _Refused("no_address")

            has_body = bool(length and length != "0") or "transfer-encoding" in request.headers
            target = path.encode("ascii") + (b"?" + query if query else b"")
            # Before anything leaves: a website can act on a request whose sender never finishes it.
            seen["entry"] = await activity.record(
                redis, "used", key=key, identity=identity, required=True, host=host, method=request.method,
                path=path, agent=seen["agent"], stand_in=standins.short_id(seen["stand_in"]))
            http = client()
            reply = await _send(http, request, addresses[:3], scheme=scheme, host=host, name=name, port=port,
                                target=target, headers=[(b"Host", host.encode()), *headers, (slot_name, slot_value),
                                                        (b"Accept-Encoding", b"identity")],
                                has_body=has_body, max_body=max_body)
            if not _readable(reply):
                seen["answered"] = reply.status_code
                await reply.aclose()
                raise _Refused("unreadable_reply")
        except _Refused as exc:
            await _close(http)
            return await refuse(exc.reason, request, identity, key=key, **seen)
        except RuntimeError as exc:
            await _close(http)
            logger.error("exchange: vault unavailable: %s", type(exc).__name__)
            return await refuse("vault_down", request, identity, key=key, **seen)
        except BaseException:
            await _close(http)
            raise

        await activity.outcome(redis, seen["entry"], key=key, status=reply.status_code)
        scrubber = Scrubber([secret["value"]], pairs)

        async def body() -> AsyncIterator[bytes]:
            broken = ""
            try:
                async for chunk in reply.aiter_raw():
                    if out := scrubber.feed(chunk):
                        yield out
            except Exception as exc:  # noqa: BLE001
                broken = type(exc).__name__
            if broken:
                # Raised out here, with nothing attached: the original quotes what the website sent, which
                # can be the key, and the server writes whatever ends a reply into its log.
                logger.warning("exchange: reply from %s broke off: %s", host, broken)
                raise _BrokeOff
            if out := scrubber.finish():
                yield out

        async def close() -> None:
            for part in (reply, http):
                try:
                    await part.aclose()
                except Exception as exc:  # noqa: BLE001 - as above
                    logger.warning("exchange: closing: %s", type(exc).__name__)
            if scrubber.found:
                # Rare from a service that behaves, and also what guessing a weak value looks like.
                await activity.record(redis, "echoed", key=key, identity=identity, host=host, method=request.method,
                                      path=path, agent=seen["agent"])
                await tell(redis, "echoed", identity, key=key, host=host)

        response = _PassedOn(body(), reply.status_code, close)
        response.raw_headers = []
        for header, value in reply.headers.raw:
            low = header.lower()
            if low in _NEVER_RETURNED or low.startswith(b"x-firekeep-"):
                continue
            if low == b"location":
                value = _location(value.decode("latin-1"), host, target.decode("ascii"), rules).encode("latin-1")
            if scrubber.whole(header) == header and scrubber.whole(low) == low:
                response.raw_headers.append((low, scrubber.whole(value)))
        return response

    return router


async def _close(http: httpx.AsyncClient | None) -> None:
    if http is not None:
        await http.aclose()


async def _unless(work, stop):
    """The result of `work`, or ClientDisconnect when `stop` ends first."""
    working, stopping = asyncio.ensure_future(work), asyncio.ensure_future(stop)
    try:
        await asyncio.wait({working, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done():
            raise ClientDisconnect
        return working.result()
    finally:
        for task in (working, stopping):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task


async def _send(http: httpx.AsyncClient, request: Request, addresses: list[str], *, scheme: str, host: str,
                name: str, port: int, target: bytes, headers: list[tuple[bytes, bytes]], has_body: bool,
                max_body: int) -> httpx.Response:
    uploaded = asyncio.Event()
    if not has_body:
        uploaded.set()

    async def content() -> AsyncIterator[bytes]:
        total, arriving = 0, request.stream()
        while True:
            try:
                chunk = await asyncio.wait_for(anext(arriving), _UPLOAD_PAUSE)
            except StopAsyncIteration:
                uploaded.set()
                return
            except asyncio.TimeoutError:
                raise _Stalled from None
            total += len(chunk)
            if total > max_body:
                raise _TooLarge
            yield chunk

    async def left() -> None:
        await uploaded.wait()
        while (await request.receive())["type"] != "http.disconnect":
            pass

    for address in addresses:
        dial = f"[{address}]" if ":" in address else address
        # `target` sends the path byte for byte as it was checked; httpx would tidy it first.
        outgoing = http.build_request(
            request.method, f"{scheme}://{dial}:{port}/", headers=headers,
            content=content() if has_body else None,
            extensions={"target": target, **({"sni_hostname": name} if scheme == "https" else {})},
        )
        quiet = _sending.set(True)
        try:
            return await _unless(http.send(outgoing, stream=True), left())
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Nothing was sent, so the text cannot quote the request, and the next address may be tried
            # with the body untouched.
            logger.warning("exchange: could not connect to %s: %s %s", name, type(exc).__name__, exc)
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise _Refused("bad_certificate") from None
        except _TooLarge:
            raise _Refused("too_large") from None
        except _Stalled:
            raise _Refused("stalled") from None
        except ClientDisconnect:
            raise _Refused("left") from None
        except httpx.HTTPError as exc:
            # The exception's text can quote the request; its type cannot.
            logger.warning("exchange: request to %s failed: %s", name, type(exc).__name__)
            break
        finally:
            _sending.reset(quiet)
    raise _Refused("unreachable")
