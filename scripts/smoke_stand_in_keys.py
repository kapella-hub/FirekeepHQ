"""On a running install: an agent uses a web key through the Keep and never sees it.

Run from the install's folder (install-smoke.yml does, right after `install.sh`). It goes the way
people and agents do: the owner through the dashboard's own nginx and login, the agent through this
checkout's `firekeep out` with an ordinary device key in its config. The website is a server on this host's own address that
repeats whatever it is sent, so both halves show: the real key arrived, and the reply hides it.
"""
from __future__ import annotations

import base64
import http.server
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

DASHBOARD, API = "http://127.0.0.1:8040", "http://127.0.0.1:8100"
REAL, PASSWORD = "smoke-" + secrets.token_hex(20), "smoke vault " + secrets.token_hex(8)
arrived: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'ok' if ok else 'FAILED'}  {what}")
    if not ok:
        print(f"::error::stand-in keys: {what}")
        sys.exit(1)


def call(url: str, body: dict | None = None, *, method: str | None = None, **headers: str) -> tuple[int, str, Message]:
    request = urllib.request.Request(
        url, method=method or ("POST" if body is not None else "GET"),
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, reply.read().decode(), reply.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers


class Website(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        arrived.append(self.headers.get("Authorization", ""))
        body = json.dumps({"you_sent": arrived[-1]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def own_address() -> str:
    """The address containers reach this host at. A UDP connect sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]


def start_helper(device_key: str, folder: str) -> tuple[str, subprocess.Popen]:
    """`firekeep out serve`, as the gateway starts it. Returns the address agents send to."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = Path(folder) / "config"
    config.write_text(f"[identity]\nagent_id = smoke-agent\n[server]\nkind = ports\nscheme = http\nhost = 127.0.0.1\n"
                      f"api_key = {device_key}\n[out]\nport = {port}\n")
    helper = subprocess.Popen(
        [sys.executable, "-m", "firekeep_client.cli", "out", "serve"], stdout=subprocess.DEVNULL,
        env={**os.environ, "PYTHONPATH": str(Path("client").resolve()), "FIREKEEP_CONFIG": str(config)})
    for _ in range(100):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    return f"http://127.0.0.1:{port}", helper


def main() -> None:
    login = dict(line.split("=", 1) for line in Path("dashboard/.htpasswd.cred").read_text().split())
    owner = {"Authorization": "Basic " + base64.b64encode(f"{login['user']}:{login['pass']}".encode()).decode()}
    vault = f"{DASHBOARD}/api/cortex/vault"
    website = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Website)
    threading.Thread(target=website.serve_forever, daemon=True).start()
    host = f"{own_address()}:{website.server_port}"

    page = call(DASHBOARD + "/", **owner)
    check(page[0] == 200 and "frame-ancestors 'none'" in page[2].get("Content-Security-Policy", ""),
          "the dashboard is served with its policy")

    secret = {"key": "smoke.web", "value": REAL,
              "rules": {"use": "web", "hosts": [host], "internal": True, "plain_http": True}}
    check(call(vault + "/secrets", secret, **owner)[0] == 409, "nothing can be opened before a password is set")
    done = subprocess.run(["bash", "deploy/firekeep-admin", "vault-password", "set"], input=PASSWORD + "\n",
                          text=True, capture_output=True)
    check(done.returncode == 0, f"the password is set on the host {done.stderr[-300:] if done.returncode else ''}")
    check(call(vault + "/secrets", secret, **owner)[0] == 403, "the dashboard login alone is not enough")
    status, text, _ = call(vault + "/unlock", {"password": PASSWORD}, **owner)
    check(status == 200, "the password opens the vault")
    unlocked = {**owner, "X-Vault-Unlock": json.loads(text)["token"]}
    check(call(vault + "/secrets", secret, **unlocked)[0] == 200, "a person sets up a web key")

    status, text, _ = call(f"{DASHBOARD}/api/cortex/auth/keys",
                           {"agent_id": "smoke-agent", "scopes": ["vault:read"]}, **owner)
    check(status in (200, 201), "an ordinary device key exists")
    device_key = json.loads(text)["api_key"]
    device = {"X-API-Key": device_key}
    status, text, _ = call(f"{API}/vault/secrets/smoke.web", **device)
    check(status == 403 and REAL not in text, "the agent cannot read the value")
    status, text, _ = call(f"{API}/vault/standins", {"key": "smoke.web"}, **device)
    check(status == 200 and REAL not in text, "the agent gets a stand-in")
    stand_in = {"Authorization": "Bearer " + json.loads(text)["stand_in"]}

    with tempfile.TemporaryDirectory() as folder:
        address, helper = start_helper(device_key, folder)
        try:
            through_the_helper(address, host, stand_in)
        finally:
            helper.terminate()
            helper.wait(10)
    seen = call(f"{vault}/activity?key=smoke.web", **owner)[1]
    check('"used"' in seen and host in seen, "the owner sees the use")

    logs = subprocess.run(["docker", "compose", "logs", "--no-color"], text=True, capture_output=True).stdout
    check(REAL not in logs and PASSWORD not in logs, "neither the key nor the password is in any log")
    check(call(vault + "/secrets/smoke.web", method="DELETE", **unlocked)[0] == 200, "and it can be deleted again")


def through_the_helper(address: str, host: str, stand_in: dict) -> None:
    status, text, _ = call(f"{address}/{host}/v1/things", {"a": 1}, **stand_in)
    check(status == 200 and arrived == [f"Bearer {REAL}"], f"the website receives the real key ({status} {text[:200]})")
    check(REAL not in text and "you_sent" in text, "the reply hides it")
    refused = call(f"{address}/example.com/", {"a": 1}, **stand_in)
    check(refused[0] == 403 and len(arrived) == 1, "it works at no other website")


if __name__ == "__main__":
    main()
