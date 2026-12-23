"""`firekeep out`: the address on this machine that stand-in keys are used with.

An agent sends its request to http://127.0.0.1:8799/api.example.com/... with a stand-in key where the
real one would go. This passes it to the Keep, which swaps the stand-in for the real key and sends it
on (vault/exchange.py). The real key never reaches this machine.

Why a local process at all: tools can change the address they call and the key they send, but not add
a second key. The Keep needs this device's own key next to the stand-in, and this adds it, so that key
does not have to be handed to the agent either.

What it must never become is a way to use this device's key for anything else. So it listens on
loopback only, sends nothing on without a stand-in, and can reach only the Keep's /out/ route.

Before an agent is pointed here, `ensure` makes the listener prove it holds this device's key.
Another user of the same machine could be listening on the port first, and would otherwise be sent our
requests.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import http.client
import json
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from firekeep_client import __version__, background, childenv, jobobject, resolver
from firekeep_client.stdio import pin_import_paths
from firekeep_client.transport import _build_ssl_context

HOST = "127.0.0.1"
DEFAULT_PORT = 8799
# What the server writes where this address belongs (cortex/app/mcp_server.py).
MARKER = "{{FIREKEEP_OUT}}"

_STATUS = "/_firekeep/status"
_STOP = "/_firekeep/stop"
_PROOF = "X-Firekeep-Proof"
_STAND_IN = re.compile(r"fks_[A-Za-z0-9_-]{43}")
# The whole header, or one word and then the stand-in ("Bearer fks_...", "token fks_...").
_WHOLE = re.compile(r"(?:\S+ +)?(fks_[A-Za-z0-9_-]{43})")
_WEBSITE = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::[0-9]{1,5})?")
_HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection", "te",
               "trailer", "transfer-encoding", "upgrade", "content-length", "host", "expect"}
_CHUNK = 64 * 1024
# A little longer than the Keep waits for the website, so its explanation arrives first.
_TIMEOUT = 620.0


class OutError(RuntimeError):
    """The helper cannot be used. The text is for the person or agent reading it."""


def port(cfg=None) -> int:
    """`[out] port` in the client config, for a machine where 8799 is taken."""
    try:
        cfg = cfg or resolver.load_config()
        value = int(cfg.get("out", "port", fallback=DEFAULT_PORT))
    except (resolver.ConfigError, ValueError):
        return DEFAULT_PORT
    return value if 1024 <= value <= 65535 else DEFAULT_PORT


def address(at: int | None = None) -> str:
    return f"http://{HOST}:{at or port()}"


def _device_key() -> str:
    return resolver.resolve("cortex").headers.get("X-API-Key", "")


def _proof(key: str, text: str) -> str:
    return hmac.new(key.encode(), f"firekeep-out:{text}".encode(), hashlib.sha256).hexdigest()


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())


def _older(version: str) -> bool:
    """Is a helper of this version older than us? One that cannot be read is not replaced."""
    def numbers(text: str) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", text)[:3]]
    return bool(numbers(version)) and numbers(version) < numbers(__version__)


# --- the request, as the Keep wants it --------------------------------------------------------------

class _Refused(Exception):
    def __init__(self, status: int, reason: str, text: str) -> None:
        super().__init__(text)
        self.status, self.reason, self.text = status, reason, text


def _in_basic(value: str) -> str | None:
    kind, _, coded = value.partition(" ")
    if kind.lower() != "basic":
        return None
    try:
        found = _STAND_IN.search(base64.b64decode(coded.strip(), validate=True).decode("utf-8", "replace"))
    except (binascii.Error, ValueError):
        return None
    return found.group() if found else None


def take_stand_in(target: str, headers: list[tuple[str, str]]) -> tuple[str, str, list[tuple[str, str]]]:
    """(stand-in, target without it, headers without it).

    Tools put a key in the header they know, sometimes in two of them, sometimes in the address. It is
    taken out of each; the Keep writes the real key into the place its owner configured. A stand-in in
    the middle of something longer is left there, and the Keep refuses it with an explanation.
    """
    found: list[str] = []
    kept = []
    for name, value in headers:
        whole = _WHOLE.fullmatch(value.strip())
        stand_in = whole.group(1) if whole else _in_basic(value)
        if stand_in:
            found.append(stand_in)
        else:
            kept.append((name, value))
    path, mark, query = target.partition("?")
    if mark:
        parts = []
        for part in query.split("&"):
            value = part.partition("=")[2]
            if _STAND_IN.fullmatch(value):
                found.append(value)
            else:
                parts.append(part)
        target = path + ("?" + "&".join(parts) if parts else "")
    if not found:
        raise _Refused(400, "no_stand_in", "This request carries no stand-in key. Get one with vault_retrieve and "
                                           "put it where the real key would go.")
    if len(set(found)) > 1:
        raise _Refused(400, "misplaced", "This request carries two different stand-in keys. Send one.")
    return found[0], target, kept


def check_target(target: str) -> None:
    """Only /<website>/<path>, so nothing here can be steered at another part of the Keep."""
    path = target.partition("?")[0]
    website = path[1:].partition("/")[0]
    if not path.startswith("/") or not _WEBSITE.fullmatch(website):
        raise _Refused(404, "no_website", f"Put the website's name first: {address()}/api.example.com/...")
    if not target.isascii():
        raise _Refused(400, "unclear_path", "Write the address with %-encoding, not with accents or symbols.")
    # A proxy in front of the Keep may resolve dot segments before the Keep sees them.
    for segment in re.split(r"[/\\]", unquote(unquote(path))):
        if segment in (".", ".."):
            raise _Refused(400, "unclear_path", "Write the address without . or .. in it.")


class _HungUp(Exception):
    """The tool went away before its request was complete."""


def _read(stream, size: int) -> bytes:
    try:
        data = stream.read(size)
    except OSError as exc:
        raise _HungUp from exc
    if not data:
        raise _HungUp
    return data


def _sized(stream, size: int):
    while size:
        data = _read(stream, min(size, _CHUNK))
        size -= len(data)
        yield data


def _chunked(stream):
    """A chunked request body, decoded; http.server leaves that to us."""
    while True:
        try:
            size = int(stream.readline(1024).split(b";", 1)[0].strip(), 16)
        except (OSError, ValueError) as exc:
            raise _HungUp from exc
        if size < 0:
            raise _HungUp
        if size == 0:
            while stream.readline(8192) not in (b"\r\n", b"\n", b""):
                pass
            return
        yield from _sized(stream, size)
        stream.readline(8)


def _connect(endpoint) -> tuple[http.client.HTTPConnection, str]:
    base = urlsplit(endpoint.rest_base)
    if base.scheme == "https":
        conn = http.client.HTTPSConnection(base.hostname, base.port, timeout=_TIMEOUT,
                                           context=_build_ssl_context(endpoint.verify))
    else:
        conn = http.client.HTTPConnection(base.hostname, base.port, timeout=_TIMEOUT)
    return conn, base.path.rstrip("/") + "/out"


def _endpoint():
    """The Keep's address and this device's key. Tried twice: the file may be in the middle of being saved."""
    try:
        endpoint = resolver.resolve("cortex")
        if endpoint.headers.get("X-API-Key"):
            return endpoint
    except resolver.ConfigError:
        pass
    time.sleep(0.2)
    endpoint = resolver.resolve("cortex")
    if not endpoint.headers.get("X-API-Key"):
        raise resolver.ConfigError("it has no key of its own")
    return endpoint


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "firekeep-out", ""
    timeout = _TIMEOUT

    def log_message(self, *_args) -> None:
        """Nothing is written down here. The Keep records each use; a request line may be private."""

    def _say(self, status: int, body: dict, reason: str = "") -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if reason:
            self.send_header("X-Firekeep-Refused", reason)
        # The request's body may be unread, and would be taken for the next request.
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _own_route(self) -> bool:
        path, _, query = self.path.partition("?")
        if path == _STATUS and self.command == "GET":
            nonce = re.sub(r"[^A-Za-z0-9_-]", "", query.partition("nonce=")[2])[:100]
            self._say(200, {"version": __version__,
                            "proof": _proof(_device_key(), f"status:{self.server.server_port}:{nonce}")})
            return True
        if path == _STOP and self.command == "POST":
            if not _same(self.headers.get(_PROOF, ""), _proof(_device_key(), "stop")):
                raise _Refused(403, "not_yours", "This helper belongs to someone else.")
            self._say(200, {"status": "stopping"})
            self.server.stop_soon()
            return True
        return False

    def _handle(self) -> None:
        conn = None
        self._started = False
        try:
            # A web page can make a browser call this address, also under a name of its own choosing. No
            # browser is ever a tool with a stand-in key, and a browser says that it is one: Origin on
            # what scripts and forms send, Sec-Fetch-Site on the rest.
            if self.headers.get("Host", "").lower() not in {
                    f"{name}:{self.server.server_port}" for name in (HOST, "localhost")}:
                raise _Refused(403, "wrong_name", f"Use {address(self.server.server_port)}.")
            if "Origin" in self.headers or self.headers.get("Sec-Fetch-Site", "none").lower() != "none":
                raise _Refused(403, "web_page", "Web pages may not use this address.")
            if self._own_route():
                return
            check_target(self.path)
            if resolver.is_bypassed():
                raise _Refused(503, "personal_mode", "Firekeep is in personal mode, so stand-in keys are off. "
                                                     "`firekeep personal off` turns them back on.")
            stand_in, target, headers = take_stand_in(self.path, self.headers.items())
            conn = self._send_on(stand_in, target, headers)
            self._pass_back(conn.getresponse())
        except _Refused as exc:
            self._say(exc.status, {"detail": exc.text, "refused_by": "firekeep", "reason": exc.reason}, exc.reason)
        except resolver.ConfigError as exc:
            self._say(503, {"detail": f"This machine is not connected to a Keep: {exc}", "refused_by": "firekeep",
                            "reason": "not_connected"}, "not_connected")
        except _HungUp:
            self.close_connection = True
        except (OSError, http.client.HTTPException) as exc:
            self.close_connection = True
            if not self._started:
                self._say(502, {"detail": f"The Keep could not be reached ({type(exc).__name__}).",
                                "refused_by": "firekeep", "reason": "keep_unreachable"}, "keep_unreachable")
        finally:
            if conn is not None:
                conn.close()

    def _send_on(self, stand_in: str, target: str, headers: list[tuple[str, str]]) -> http.client.HTTPConnection:
        endpoint = _endpoint()  # each time, so a new key or address is picked up at once
        conn, prefix = _connect(endpoint)
        ours = {**endpoint.headers, "X-Firekeep-Stand-In": stand_in}
        # One helper serves every agent here, so its own name says nothing. The Keep knows who asked.
        ours.pop("X-Agent-Id", None)
        headers = [(name, value) for name, value in headers if name.lower() != "x-agent-id"]
        skip = _HOP_BY_HOP | {name.lower() for name in ours}
        skip |= {n.strip().lower() for n in self.headers.get("Connection", "").split(",")}
        chunked = "chunked" in self.headers.get("Transfer-Encoding", "").lower()
        length = self.headers.get("Content-Length")
        if chunked and length is not None or len(self.headers.get_all("Content-Length") or []) > 1:
            raise _Refused(400, "unclear_length", "This request gives its length twice.")
        if length is not None and not (length.isascii() and length.isdigit()):
            raise _Refused(400, "unclear_length", "This request's length cannot be read.")
        conn.putrequest(self.command, prefix + target, skip_accept_encoding=True)
        for name, value in headers:
            if name.lower() not in skip:
                conn.putheader(name, value.encode("latin-1", "replace"))
        for name, value in ours.items():
            conn.putheader(name, value)
        body = None
        if chunked:
            conn.putheader("Transfer-Encoding", "chunked")
            body = _chunked(self.rfile)
        elif length is not None:
            conn.putheader("Content-Length", length)
            body = _sized(self.rfile, int(length))
        try:
            conn.endheaders(body, encode_chunked=chunked)
        except (BrokenPipeError, ConnectionResetError):
            # The Keep refused part-way through an upload. Its answer says why, so go and read it.
            self.close_connection = True
        return conn

    def _pass_back(self, reply: http.client.HTTPResponse) -> None:
        bare = self.command == "HEAD" or reply.status in (204, 304)
        self._started = True
        self.send_response_only(reply.status, reply.reason)
        for name, value in reply.getheaders():
            if name.lower() not in _HOP_BY_HOP:
                self.send_header(name, value)
        length = reply.getheader("Content-Length")
        chunked = not bare and length is None and self.request_version != "HTTP/1.0"
        if length is not None:
            self.send_header("Content-Length", length)
        elif chunked:
            self.send_header("Transfer-Encoding", "chunked")
        elif not bare:
            self.close_connection = True
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if bare:
            return
        # read1 returns what has arrived, so a streamed answer reaches the tool as it is written.
        passed = 0
        while data := reply.read1(_CHUNK):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
            self.wfile.flush()
            passed += len(data)
        if chunked:
            self.wfile.write(b"0\r\n\r\n")
        elif length is not None and str(passed) != length.strip():
            self.close_connection = True  # cut short; the tool must not wait for the rest

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _handle


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # On Windows "reuse" would let a second program take a port that is in use.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Without this the port cannot be taken again for a while after an update stops the old helper.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # HTTPServer.server_bind looks up this machine's name, which can take seconds.
        self.socket.bind(self.server_address)
        self.server_name, self.server_port = self.socket.getsockname()[:2]

    def shutdown_request(self, request) -> None:
        """Take in what the tool was still sending; closing on it would throw away our answer."""
        try:
            request.shutdown(socket.SHUT_WR)
            request.settimeout(1.0)
            left = 16 * 1024 * 1024
            while left > 0 and (data := request.recv(_CHUNK)):
                left -= len(data)
        except OSError:
            pass
        self.close_request(request)

    def handle_error(self, request, client_address) -> None:
        """A tool that hangs up is not news."""

    def stop_soon(self) -> None:
        threading.Thread(target=self.shutdown, daemon=True).start()


# --- starting, checking, stopping --------------------------------------------------------------------

def _ask(method: str, path: str, headers: dict | None = None, at: int | None = None) -> dict | None:
    """The helper's answer; None when nothing listens, {} when what listens does not answer like ours.

    Whatever holds the port may be anything, so the whole exchange has two seconds and little room."""
    until = time.monotonic() + 2
    where = at or port()
    try:
        conn = socket.create_connection((HOST, where), timeout=2)
    except OSError:
        return None
    with conn:
        try:
            lines = [f"{method} {path} HTTP/1.1", f"Host: {HOST}:{where}", "Content-Length: 0", "Connection: close",
                     *(f"{name}: {value}" for name, value in (headers or {}).items())]
            conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            data = b""
            while len(data) < 8192 and (left := until - time.monotonic()) > 0:
                conn.settimeout(left)
                if not (more := conn.recv(8192)):
                    break
                data += more
            head, _, body = data.partition(b"\r\n\r\n")
            answer = json.loads(body) if head.split(b" ")[1:2] == [b"200"] else {}
            return answer if isinstance(answer, dict) else {}
        except (OSError, ValueError, RecursionError):
            return {}


def running() -> str | None:
    """The version of our own running helper; None when nothing listens. OutError when it is not ours."""
    nonce, at = secrets.token_urlsafe(16), port()
    answer = _ask("GET", f"{_STATUS}?nonce={nonce}", at=at)
    if answer is None:
        return None
    # The port is part of what is signed. Otherwise a program on this port could pass our question on to
    # a helper of ours that is still running on another, and hand us its answer.
    if not _same(str(answer.get("proof", "")), _proof(_device_key(), f"status:{at}:{nonce}")):
        raise OutError(f"Another program is using port {port()} on this machine. Choose a free one in "
                       f"{resolver._config_path()}: a section [out] with the line port = 8801.")
    return str(answer.get("version", ""))


def stop(wait: float = 3.0) -> bool:
    """Stop our own helper. False when there was none."""
    if running() is None:
        return False
    _ask("POST", _STOP, {_PROOF: _proof(_device_key(), "stop")})
    until = time.monotonic() + wait
    while time.monotonic() < until:
        if _ask("GET", _STATUS) is None:
            break
        time.sleep(0.05)
    return True


def _used_file() -> Path:
    return resolver._config_path().parent / "out-used"


def _start() -> None:
    environment = childenv.child_environment("out")
    environment["FIREKEEP_CONFIG"] = str(resolver._config_path())
    # Outside the gateway's job: on Windows it would otherwise end with the first agent that closes.
    # Not in the folder the agent has open: `python -m` looks for modules there first, so a project with a
    # file named secrets.py would have it run here, next to this device's key.
    jobobject.popen_outside_job([sys.executable, "-m", "firekeep_client.cli", "out", "serve"], env=environment,
                                cwd=str(resolver._config_path().parent), **background.popen_kwargs())


def ensure(wait: float = 8.0) -> str:
    """Our helper is running, no older than we are. Returns its address, or raises OutError."""
    if not _device_key():
        raise OutError("This machine has no Firekeep key of its own. Run `firekeep join` first.")
    version = running()
    try:
        _used_file().touch()
    except OSError:
        pass  # then it does not come back by itself after a restart, and that is all
    if version is not None and not _older(version):
        # A newer one too: an agent opened before an update would otherwise replace the new helper with
        # another new one at every request, cutting off whoever is using it.
        return address()
    if version is not None:
        stop()
    try:
        _start()
    except (OSError, subprocess.SubprocessError) as exc:
        raise OutError(f"The local helper could not be started ({type(exc).__name__}). "
                       "Run `firekeep out serve` in a terminal.") from exc
    until = time.monotonic() + wait
    while time.monotonic() < until:
        if running() is not None:
            return address()
        time.sleep(0.05)
    raise OutError("The local helper did not start. Run `firekeep out serve` in a terminal to see why.")


def resume() -> None:
    """Bring the helper back after a restart, on a machine that has used it. Never raises."""
    try:
        if _used_file().exists() and not resolver.is_bypassed():
            ensure()
    except Exception:  # noqa: BLE001 - a helper that cannot start must not cost anyone their session
        pass


def fill_in(result: object) -> object:
    """Put this machine's address into what vault_retrieve said, once it is safe to use."""
    if MARKER not in json.dumps(result, ensure_ascii=False):
        return result
    try:
        where, note = ensure(), ""
    except Exception as exc:  # noqa: BLE001 - whatever is wrong here, the agent must get its answer
        why = str(exc) if isinstance(exc, (OutError, resolver.ConfigError)) else type(exc).__name__
        where, note = address(), f"\n\nNot usable yet: {why}"

    def fill(value):
        if isinstance(value, str):
            return value.replace(MARKER, where) + note if MARKER in value else value
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        return value

    return fill(result)


def serve() -> int:
    pin_import_paths()  # an update must not mix two versions into this process
    try:
        server = Server((HOST, port()), Handler)
    except OSError as exc:
        print(f"firekeep out: port {port()} on this machine cannot be used: {exc.strerror or exc}", file=sys.stderr)
        return 1
    print(f"firekeep out: listening on {address(server.server_port)}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def run(args) -> int:
    try:
        if args.action == "serve":
            return serve()
        if args.action == "stop":
            print("firekeep out: stopped" if stop() else "firekeep out: was not running")
            _used_file().unlink(missing_ok=True)
            return 0
        version = running()
        print(f"firekeep out: running at {address()} (version {version})" if version
              else "firekeep out: not running. It starts by itself when an agent asks for a key.")
        return 0
    except (OutError, resolver.ConfigError) as exc:
        print(f"firekeep out: {exc}", file=sys.stderr)
        return 1
