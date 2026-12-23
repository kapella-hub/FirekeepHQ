"""The local helper, over real sockets: a stand-in Keep on one side, ordinary HTTP clients on the other."""
import base64
import http.client
import json
import os
import socket
import subprocess
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from firekeep_client import gateway, out, resolver

KEY = "nxs_device_key"
FKS = "fks_" + "a1B2c3D4" * 5 + "xyz"
OTHER = "fks_" + "z" * 43


class Keep(ThreadingHTTPServer):
    """Records what arrives and answers as told."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _KeepHandler)
        self.seen, self.answer = [], lambda h: h.reply(200, b'{"ok":true}')
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


class _KeepHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, status, body=b"", **headers):
        self.send_response_only(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def piece(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def handle_any(self):
        if "chunked" in self.headers.get("Transfer-Encoding", ""):
            body = b"".join(out._chunked(self.rfile))
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.command, self.path, self.headers, body))
        self.server.answer(self)

    do_GET = do_POST = do_PUT = do_HEAD = do_DELETE = handle_any


@pytest.fixture
def keep(tmp_path, monkeypatch):
    server = Keep()
    config = tmp_path / "config"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    config.write_text(textwrap.dedent(f"""\
        [identity]
        agent_id = tester
        [server]
        kind = paths
        scheme = http
        base_url = http://127.0.0.1:{server.server_port}
        verify_tls = false
        api_key = {KEY}
        [out]
        port = {free}
        """))
    monkeypatch.setenv("FIREKEEP_CONFIG", str(config))
    monkeypatch.delenv("FIREKEEP_BYPASS", raising=False)
    server.config = config
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def helper(keep):
    server = out.Server((out.HOST, out.port()), out.Handler)

    def serve():
        server.serve_forever(0.02)
        server.server_close()
    threading.Thread(target=serve, daemon=True).start()
    yield server
    server.shutdown()


def call(method, path, headers=None, body=None, at=None, **kw):
    conn = http.client.HTTPConnection(out.HOST, at or out.port(), timeout=10)
    conn.request(method, path, body=body, headers=headers or {}, **kw)
    reply = conn.getresponse()
    data = reply.read()
    conn.close()
    return reply, data


class TestPassingOn:
    @pytest.mark.parametrize("headers", [
        {"Authorization": f"Bearer {FKS}"}, {"Authorization": FKS}, {"x-api-key": FKS}, {"X-API-Key": FKS},
        {"Authorization": f"token {FKS}"}, {"xi-api-key": FKS},
        {"Authorization": "Basic " + base64.b64encode(f"user:{FKS}".encode()).decode()},
        {"Authorization": "Basic " + base64.b64encode(f"{FKS}:".encode()).decode()},
        {"Authorization": f"Bearer {FKS}", "x-api-key": FKS},
    ])
    def test_the_stand_in_is_found_wherever_a_tool_puts_it(self, keep, helper, headers):
        reply, data = call("GET", "/api.example.com/v1/models?limit=2", {**headers, "X-Kept": "yes"})
        assert reply.status == 200 and data == b'{"ok":true}'
        [(method, path, got, _)] = keep.seen
        assert (method, path) == ("GET", "/api/cortex/out/api.example.com/v1/models?limit=2")
        assert got.get_all("X-API-Key") == [KEY] and got["X-Firekeep-Stand-In"] == FKS and got["X-Kept"] == "yes"
        assert got["Authorization"] is None and got["xi-api-key"] is None

    def test_out_of_the_address_too_leaving_the_rest_as_it_was(self, keep, helper):
        call("GET", f"/api.example.com/v1/a%2Fb?q=x%20y&key={FKS}&z=")
        assert keep.seen[0][1] == "/api/cortex/out/api.example.com/v1/a%2Fb?q=x%20y&z="

    def test_a_stand_in_inside_something_longer_is_left_for_the_keep_to_refuse(self, keep, helper):
        call("GET", "/api.example.com/", {"Authorization": f"Bearer {FKS}", "X-Note": f"mine is {FKS} ok"})
        assert keep.seen[0][2]["X-Note"] == f"mine is {FKS} ok"

    def test_bodies_arrive_whole_sized_and_chunked(self, keep, helper):
        big = os.urandom(3_000_000)
        call("POST", "/api.example.com/up", {"Authorization": FKS}, big)
        call("POST", "/api.example.com/up", {"Authorization": FKS}, iter([big[:10], big[10:70_000], big[70_000:]]),
             encode_chunked=True)
        assert [body == big for *_, body in keep.seen] == [True, True]

    def test_a_streamed_answer_arrives_as_it_is_written(self, keep, helper):
        go = threading.Event()

        def slow(h):
            h.send_response_only(200)
            h.send_header("Transfer-Encoding", "chunked")
            h.send_header("Content-Type", "text/event-stream")
            h.end_headers()
            h.piece(b"data: one\n\n")
            go.wait(5)
            h.piece(b"data: two\n\n")
            h.wfile.write(b"0\r\n\r\n")
        keep.answer = slow
        conn = http.client.HTTPConnection(out.HOST, out.port(), timeout=5)
        conn.request("GET", "/api.example.com/s", headers={"Authorization": FKS})
        reply = conn.getresponse()
        assert reply.read1() == b"data: one\n\n", "the first part must not wait for the second"
        go.set()
        assert reply.read() == b"data: two\n\n"

    def test_an_answer_cut_short_does_not_look_complete(self, keep, helper):
        def cut(h):
            h.send_response_only(200)
            h.send_header("Transfer-Encoding", "chunked")
            h.end_headers()
            h.piece(b"half")
            h.close_connection = True
            h.connection.shutdown(socket.SHUT_RDWR)
        keep.answer = cut
        with pytest.raises((http.client.IncompleteRead, ConnectionError)):
            call("GET", "/api.example.com/s", {"Authorization": FKS})

    def test_many_requests_on_one_connection(self, keep, helper):
        conn = http.client.HTTPConnection(out.HOST, out.port(), timeout=5)
        for i, status in enumerate((200, 204, 404, 200)):
            keep.answer = lambda h, status=status: h.reply(status, b"" if status == 204 else b"x")
            conn.request("GET", f"/api.example.com/{i}", headers={"Authorization": FKS})
            reply = conn.getresponse()
            assert (reply.status, reply.read()) == (status, b"" if status == 204 else b"x")
        conn.request("HEAD", "/api.example.com/h", headers={"Authorization": FKS})
        assert conn.getresponse().read() == b""
        assert len(keep.seen) == 5

    def test_it_does_not_name_an_agent_because_it_serves_them_all(self, keep, helper):
        call("GET", "/api.example.com/", {"Authorization": FKS, "X-Agent-Id": "made-up"})
        assert keep.seen[0][2].get("X-Agent-Id") is None and keep.seen[0][2]["X-API-Key"] == KEY

    def test_an_answer_shorter_than_it_said_ends_instead_of_hanging(self, keep, helper):
        def short(h):
            h.send_response_only(200)
            h.send_header("Content-Length", "100")
            h.end_headers()
            h.wfile.write(b"only this")
            h.close_connection = True
        keep.answer = short
        with pytest.raises(http.client.IncompleteRead):
            call("GET", "/api.example.com/", {"Authorization": FKS})

    def test_a_config_caught_while_it_is_being_saved(self, keep, helper):
        whole = keep.config.read_text()
        keep.config.write_text("")
        threading.Timer(0.1, keep.config.write_text, [whole]).start()
        assert call("GET", "/api.example.com/", {"Authorization": FKS}, at=helper.server_port)[0].status == 200

    def test_the_keeps_refusal_is_passed_back_with_its_reason(self, keep, helper):
        keep.answer = lambda h: h.reply(403, b'{"detail":"not for that website"}', X_Firekeep_Refused="wrong_host")
        reply, data = call("POST", "/evil.example/", {"Authorization": FKS}, b"x")
        assert reply.status == 403 and reply.headers["X-Firekeep-Refused"] == "wrong_host" and b"website" in data


class TestNothingElseGetsThrough:
    """The helper adds this device's key. It must not do that for anything but a stand-in's request."""

    @pytest.mark.parametrize("path", [
        "/", "/../vault/secrets/k", "/api.example.com/../../vault/secrets", "/api.example.com/%2e%2e/%2E%2e/vault",
        "/api.example.com/%252e%252e/x", "/api.example.com/..%2f..%2fvault", "/api.example.com/a\\..\\b", "/./x", "/%2e%2e/x", "/-x/", "/a b/",
        "http://api.example.com/x", "/api.example.com:x/", "/user@api.example.com/", "/_firekeep/other",
    ])
    def test_a_path_that_could_reach_another_part_of_the_keep(self, keep, helper, path):
        with socket.create_connection((out.HOST, out.port()), timeout=5) as s:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{out.port()}\r\nAuthorization: {FKS}\r\n\r\n".encode())
            assert s.recv(100).split()[1] in (b"400", b"404")
        assert keep.seen == []

    @pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer sk-real"}, {"X-API-Key": KEY},
                                         {"Authorization": "Basic !!!"}, {"Authorization": "fks_short"}])
    def test_a_request_without_a_stand_in(self, keep, helper, headers):
        reply, data = call("POST", "/api.example.com/", headers, b"body")
        assert reply.status == 400 and b"vault_retrieve" in data and keep.seen == []

    def test_two_different_ones(self, keep, helper):
        assert call("GET", "/api.example.com/", {"Authorization": FKS, "x-api-key": OTHER})[0].status == 400

    @pytest.mark.parametrize("name", ["evil.example", "evil.example:{p}", "127.0.0.1", ""])
    def test_a_web_page_using_a_name_of_its_own(self, keep, helper, name):
        reply, _ = call("GET", "/api.example.com/", {"Authorization": FKS, "Host": name.format(p=out.port())})
        assert reply.status == 403 and keep.seen == []

    @pytest.mark.parametrize("extra", [{"Origin": "https://evil.example"}, {"Origin": "null"},
                                       {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}])
    def test_a_web_page_that_sends_a_stand_in_shaped_key(self, keep, helper, extra):
        reply, _ = call("GET", f"/api.example.com/?k={FKS}", extra)
        assert reply.status == 403 and not keep.seen

    def test_a_length_given_two_ways(self, keep, helper):
        with socket.create_connection((out.HOST, out.port()), timeout=5) as s:
            s.sendall(f"POST /api.example.com/ HTTP/1.1\r\nHost: localhost:{out.port()}\r\nAuthorization: {FKS}\r\n"
                      "Content-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n".encode())
            assert s.recv(100).split()[1] == b"400"
        assert keep.seen == []

    def test_personal_mode(self, keep, helper):
        resolver.set_personal(True)
        try:
            assert call("GET", "/api.example.com/", {"Authorization": FKS})[0].status == 503 and keep.seen == []
        finally:
            resolver.set_personal(False)

    def test_it_listens_on_this_machine_only(self, helper):
        assert helper.server_address[0] == "127.0.0.1"

    def test_a_refusal_survives_an_unread_upload(self, keep, helper):
        reply, data = call("POST", "/api.example.com/", {}, b"x" * 2_000_000)
        assert reply.status == 400 and b"stand-in" in data

    def test_nothing_is_printed(self, keep, helper, capfd):
        call("GET", f"/api.example.com/?key={FKS}")
        call("GET", "/nothing-here-with-secret")
        assert capfd.readouterr() == ("", "")

    def test_the_keep_being_away_is_said_plainly(self, keep, helper):
        keep.shutdown()
        keep.server_close()
        reply, data = call("GET", "/api.example.com/", {"Authorization": FKS})
        assert reply.status == 502 and b"Keep could not be reached" in data


class TestStartingAndStopping:
    @pytest.fixture
    def real(self, keep, monkeypatch):
        """The helper as the gateway starts it: another process."""
        started = []
        popen = subprocess.Popen

        def spy(argv, **kw):
            # The kit is not installed in every test run, and -I ignores PYTHONPATH: same flags, same module,
            # with this checkout added first.
            python, isolated, dash_m, module, *rest = argv
            assert (isolated, dash_m) == ("-I", "-m")
            source = os.path.dirname(os.path.dirname(out.__file__))
            code = (f"import runpy, sys; sys.path.insert(0, {source!r}); sys.argv[1:] = {rest!r}; "
                    f"runpy.run_module({module!r}, run_name='__main__', alter_sys=True)")
            started.append(popen([python, isolated, "-c", code], **kw))
            return started[-1]
        monkeypatch.setattr(out.jobobject, "popen_outside_job", spy)
        yield started
        for process in started:
            process.kill()
            process.wait()

    def test_started_once_reused_replaced_when_old_and_stopped(self, keep, real, monkeypatch):
        assert out.running() is None and out.stop() is False
        where = out.ensure()
        assert where == f"http://127.0.0.1:{out.port()}" and out.ensure() == where and len(real) == 1
        assert call("GET", "/api.example.com/", {"Authorization": FKS})[0].status == 200
        monkeypatch.setattr(out, "__version__", "0.0.1")
        assert out.ensure() == where and len(real) == 1, "an agent opened before an update leaves the new one alone"
        monkeypatch.setattr(out, "__version__", "999.0.0")
        out.ensure()
        assert len(real) == 2 and real[0].wait(5) == 0, "an update replaces the old one"
        assert out.stop() and real[1].wait(5) == 0 and out.running() is None

    def test_it_comes_back_only_where_it_was_used(self, keep, real):
        out.resume()
        assert not real
        out.ensure()
        out.stop()
        out.resume()
        assert len(real) == 2 and out.running()

    def test_a_file_in_the_open_folder_is_not_run(self, keep, real, tmp_path, monkeypatch):
        project = tmp_path / "project"
        (project / "firekeep_client").mkdir(parents=True)
        for name in ("secrets.py", "configparser.py", "json.py", "firekeep_client/__init__.py"):
            (project / name).write_text(f"open({str(tmp_path / 'ran')!r}, 'w').close()\n")
        monkeypatch.chdir(project)
        out.ensure()
        assert out.running() and not (tmp_path / "ran").exists()

    def test_using_one_that_is_already_there_is_remembered_too(self, keep, helper):
        assert not out._used_file().exists()
        out.ensure()
        assert out._used_file().exists()

    def test_a_proof_from_a_helper_on_another_port_is_not_enough(self, keep, helper, monkeypatch):
        """A program on the configured port passes our question on to a helper of ours elsewhere."""
        real_port = out.port()

        class Relay(BaseHTTPRequestHandler):
            def do_GET(self):
                conn = http.client.HTTPConnection("127.0.0.1", real_port)
                conn.request("GET", self.path)
                body = conn.getresponse().read()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        relay = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        try:
            monkeypatch.setattr(out, "port", lambda cfg=None: relay.server_port)
            with pytest.raises(out.OutError, match="Another program"):
                out.running()
        finally:
            relay.shutdown()
            relay.server_close()

    @pytest.mark.parametrize("answer", [
        b'HTTP/1.1 200 OK\r\n\r\n{"proof": "\xc3\xa9", "version": "1"}', b"HTTP/1.1 200 OK\r\n\r\n" + b"[" * 8000,
        b"\xff\xfe\x00", b"", b"HTTP/1.1 200 OK\r\n\r\n[]", None])
    def test_whatever_holds_the_port_the_agent_gets_an_answer_soon(self, keep, answer):
        with socket.create_server(("127.0.0.1", out.port())) as odd:
            def talk():
                while True:
                    try:
                        conn = odd.accept()[0]
                    except OSError:
                        return
                    with conn:
                        try:
                            for piece in [answer] if answer is not None else [b"x"] * 60:
                                conn.sendall(piece)
                                if answer is None:
                                    time.sleep(0.2)  # never finishes, and never pauses long enough for a timeout
                        except OSError:
                            pass
            threading.Thread(target=talk, daemon=True).start()
            before = time.monotonic()
            filled = out.fill_in({"content": [{"type": "text", "text": out.MARKER}]})
            assert "Not usable yet" in filled["content"][0]["text"] and time.monotonic() - before < 5

    def test_the_device_key_is_not_on_its_command_line_or_in_its_environment(self, keep, monkeypatch):
        seen = {}
        monkeypatch.setenv("OPENAI_API_KEY", "sk-real")
        monkeypatch.setattr(out.jobobject, "popen_outside_job", lambda argv, **kw: seen.update(argv=argv, **kw))
        out._start()
        assert KEY not in json.dumps([seen["argv"], seen["env"]]) and "OPENAI_API_KEY" not in seen["env"]

    def test_someone_elses_program_on_the_port_is_never_used(self, keep, real):
        class Impostor(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"version": out.__version__, "proof": "0" * 64}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", out.port()), Impostor)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with pytest.raises(out.OutError, match="Another program"):
                out.ensure()
            filled = out.fill_in({"content": [{"type": "text", "text": f"{out.MARKER}/api.example.com"}]})
            assert "Not usable yet: Another program" in filled["content"][0]["text"]
            assert out.serve() == 1
        finally:
            server.shutdown()
            server.server_close()

    def test_stopping_takes_the_device_key(self, keep, helper):
        assert call("POST", "/_firekeep/stop", {"X-Firekeep-Proof": "0" * 64})[0].status == 403
        assert out.running()


class TestTheGateway:
    def _gateway(self, monkeypatch, text, backend="cortex", tool="vault_retrieve"):
        g = gateway.Gateway.__new__(gateway.Gateway)

        class Backend:
            name = backend

            def request(self, *_a, **_k):
                return {"jsonrpc": "2.0", "id": 9, "result": {"content": [{"type": "text", "text": text}],
                                                              "structuredContent": {"result": text}}}
        g.routes, g.protocol_version, g.backends = {tool: Backend()}, "x", []
        return g.handle({"id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}})["result"]

    def test_the_address_is_filled_in_everywhere_it_appears(self, keep, monkeypatch):
        monkeypatch.setattr(out, "ensure", lambda: "http://127.0.0.1:8799")
        result = self._gateway(monkeypatch, f"use {out.MARKER}/api.example.com or {out.MARKER}/x")
        assert out.MARKER not in json.dumps(result)
        assert result["structuredContent"]["result"] == \
            "use http://127.0.0.1:8799/api.example.com or http://127.0.0.1:8799/x"

    def test_nothing_starts_for_an_answer_without_one(self, keep, monkeypatch):
        monkeypatch.setattr(out, "ensure", lambda: pytest.fail("started for nothing"))
        assert self._gateway(monkeypatch, "- **Value:** x")["structuredContent"] == {"result": "- **Value:** x"}

    @pytest.mark.parametrize("where", [{"backend": "symdex"}, {"tool": "memory_recall"}])
    def test_the_marker_in_anyone_elses_text_is_left_alone(self, keep, monkeypatch, where):
        monkeypatch.setattr(out, "ensure", lambda: pytest.fail("started by a document"))
        assert out.MARKER in json.dumps(self._gateway(monkeypatch, out.MARKER, **where))


def test_a_silly_port_falls_back(keep):
    for bad in ("x", "80", "99999"):
        keep.config.write_text(keep.config.read_text().split("[out]")[0] + f"[out]\nport = {bad}\n")
        assert out.port() == out.DEFAULT_PORT


def test_the_command_line(keep, helper, capsys):
    from firekeep_client import cli
    assert cli.main(["out"]) == 0 and "running at" in capsys.readouterr().out
    assert cli.main(["out", "stop"]) == 0 and "stopped" in capsys.readouterr().out
    assert cli.main(["out", "status"]) == 0 and "not running" in capsys.readouterr().out
