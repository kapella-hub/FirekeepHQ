"""The exchange as Cortex mounts it: which addresses it dials, what agents are told, who is alerted."""
import ipaddress
import socket
from types import SimpleNamespace

import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from fastapi import FastAPI

import app.mcp_server as mcp_mod
from app import main, vault_exchange, webhooks
from app.secret_scan import scan_text
from auth import keys
from auth.asgi import FirekeepKeyAuthMiddleware
from auth.keys import ENROLLABLE_SCOPES
from vault import human, raw_reads, store
from vault.rules import parse_rules

VALUE = "sk-REAL-0123456789"


def _dns(monkeypatch, *addresses):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET6 if ":" in x else socket.AF_INET, 1, 6, "", (x, 443)) for x in addresses])


class TestAddresses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("address", ["10.1.2.3", "127.0.0.1", "169.254.169.254", "100.64.1.1", "::1", "fd12::1",
                                         "0.0.0.0"])
    async def test_an_ordinary_host_must_be_public(self, monkeypatch, address):
        _dns(monkeypatch, address)
        assert (await vault_exchange.resolve("api.example.com", 443, False))[0] == []

    @pytest.mark.asyncio
    async def test_one_private_answer_among_public_ones_spoils_all(self, monkeypatch):
        _dns(monkeypatch, "93.184.216.34", "10.0.0.5")
        for internal_ok in (False,):
            assert (await vault_exchange.resolve("api.example.com", 443, internal_ok))[0] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("address", ["10.1.2.3", "192.168.1.9", "172.20.0.9", "100.101.102.103", "fd12::1",
                                         "93.184.216.34"])
    async def test_an_internal_host_may_be_on_the_owners_network(self, monkeypatch, address):
        monkeypatch.setattr(vault_exchange, "own_networks", list)
        _dns(monkeypatch, address)
        assert (await vault_exchange.resolve("git.corp", 443, True))[0] == [address]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("address", [
        "127.0.0.1", "169.254.169.254", "0.0.0.0", "::1", "fe80::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254",
        "224.0.0.1", "100.100.100.200", "192.0.0.192", "fd00:ec2::254",
        "64:ff9b::a9fe:a9fe", "::127.0.0.1", "2002:7f00:1::", "64:ff9b:1::a9fe:a9fe", "::ffff:0:127.0.0.1"])
    async def test_internal_never_means_this_machine_or_its_cloud(self, monkeypatch, address):
        monkeypatch.setattr(vault_exchange, "own_networks", list)
        _dns(monkeypatch, address)
        assert (await vault_exchange.resolve("git.corp", 443, True))[0] == []

    @pytest.mark.asyncio
    async def test_internal_never_means_the_keeps_own_databases(self, monkeypatch):
        monkeypatch.setattr(vault_exchange, "own_networks", lambda: [ipaddress.ip_network("172.18.0.0/16")])
        for address in ("172.18.0.5", "::ffff:172.18.0.5"):
            _dns(monkeypatch, address)
            assert (await vault_exchange.resolve("redis", 6379, True))[0] == []

    @pytest.mark.asyncio
    async def test_an_unencrypted_key_never_goes_to_a_public_address(self, monkeypatch):
        monkeypatch.setattr(vault_exchange, "own_networks", list)
        for address, dialled in (("93.184.216.34", []), ("192.168.1.9", ["192.168.1.9"])):
            _dns(monkeypatch, address)
            assert (await vault_exchange.resolve("nas.home", 80, True, True))[0] == dialled

    def test_reading_the_containers_own_networks(self, tmp_path):
        route, inet6 = tmp_path / "route", tmp_path / "if_inet6"
        route.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
                         "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
                         "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
        inet6.write_text("fd0012340000000000000000000000ab 05 40 00 80     eth0\n")
        assert [str(n) for n in vault_exchange.own_networks(str(route), str(inet6))] == \
            ["172.18.0.0/16", "fd00:1234::/64"]

    def test_a_machine_without_proc_has_none(self, tmp_path):
        assert vault_exchange.own_networks(str(tmp_path / "x"), str(tmp_path / "y")) == []


@pytest_asyncio.fixture
async def keep(monkeypatch):
    """Cortex's own mounting, key check and size limit, with the MCP tools talking to it."""
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    await keys.init_auth(redis, enabled=True)
    store.init_vault(redis, Fernet.generate_key().decode())
    await raw_reads.decide_once(redis)
    device = (await keys.create_key("laptop", sorted(ENROLLABLE_SCOPES)))["api_key"]
    monkeypatch.setattr("auth.config.get_auth_settings", lambda: SimpleNamespace(ENABLED=True))
    app = FastAPI()
    main._register_admin_surface_routers(app)
    app.add_middleware(main.RequestBodySizeLimitMiddleware, max_bytes=100)
    app.add_middleware(FirekeepKeyAuthMiddleware, enabled=True, redis_url="redis://unused/7", redis_client=redis,
                       skip_paths=main.AUTH_SKIP_PREFIXES, skip_exact_paths=main.AUTH_SKIP_EXACT_PATHS)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://keep",
                             auth=mcp_mod._CallerKeyAuth())

    async def client():
        return http
    monkeypatch.setattr(mcp_mod, "_get_client", client)
    monkeypatch.setattr(mcp_mod, "get_http_headers", lambda *a, **k: {"x-api-key": device, "x-agent-id": "claude"})
    http.redis, http.device = redis, device
    yield http
    await http.aclose()
    await keys.init_auth(None, enabled=False)
    store._redis = store._fernet = None


class TestTheMount:
    @pytest.mark.asyncio
    async def test_out_is_behind_the_key_check(self, keep):
        bare = httpx.AsyncClient(transport=keep._transport, base_url="http://keep")
        assert (await bare.get("/out/api.example.com/")).status_code == 401
        assert not any("/out".startswith(p) or p.startswith("/out") for p in
                       (*main.AUTH_SKIP_PREFIXES, *main.AUTH_SKIP_EXACT_PATHS))

    @pytest.mark.asyncio
    async def test_uploads_are_measured_by_the_exchange_not_by_the_api_limit(self, keep):
        r = await keep.post("/out/api.example.com/", content=b"x" * 500)
        assert r.headers["x-firekeep-refused"] == "no_stand_in"
        assert (await keep.post("/vault/requests", content=b"x" * 500)).status_code == 413


class TestWhatAgentsAreTold:
    async def _set_up(self, value=VALUE, **rules):
        rules = parse_rules(rules, key="k", value=value).to_dict()
        await store.store_secret("k", value, rules=rules)

    @pytest.mark.asyncio
    async def test_a_web_key_comes_back_as_a_stand_in(self, keep):
        await self._set_up(use="web", hosts=["api.example.com"])
        text = await mcp_mod.vault_retrieve(key="k")
        assert "fks_" in text and "{{FIREKEEP_OUT}}/api.example.com" in text and VALUE not in text
        assert 'curl {{FIREKEEP_OUT}}/api.example.com/ -H "Authorization: Bearer fks_' in text

    @pytest.mark.asyncio
    async def test_the_owners_exception_comes_back_as_the_value(self, keep):
        await self._set_up(use="raw")
        assert f"- **Value:** {VALUE}" in await mcp_mod.vault_retrieve(key="k")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use", ["locked", None])
    async def test_a_refusal_says_whose_move_it_is(self, keep, use):
        await store.store_secret("k", VALUE, rules={"use": use} if use else None)
        text = await mcp_mod.vault_retrieve(key="k")
        assert "owner" in text and VALUE not in text and "Check FirekeepCortex logs" not in text

    @pytest.mark.asyncio
    async def test_a_missing_one_points_at_asking(self, keep):
        assert "vault_request" in await mcp_mod.vault_retrieve(key="nope")

    @pytest.mark.asyncio
    async def test_asking_leaves_a_note_with_the_agents_name(self, keep):
        assert "waiting" in await mcp_mod.vault_request(key="new", reason="to send mail", host="api.example.com")
        from vault import requests
        [note] = await requests.listing(keep.redis)
        assert (note["key"], note["agent"], note["claimed_host"]) == ("new", "claude", "api.example.com")

    @pytest.mark.asyncio
    async def test_maildex_still_finds_its_password_where_it_looks(self, keep):
        """Clients already installed read this exact line (maildex/src/firekeep_maildex/vault.py)."""
        await keep.post("/vault/secrets", json={"key": "maildex.a", "value": "mail pass"})
        assert "\n- **Value:** mail pass\n" in await mcp_mod.vault_retrieve(key="maildex.a")


class TestAroundIt:
    def test_a_stand_in_is_not_reported_as_a_secret(self):
        stand_in = "fks_" + "aB3-_" * 8 + "xyz"
        assert scan_text(f"api_key = {stand_in}") == []
        assert scan_text(f"api_key = {stand_in} and AKIA" + "ABCDEFGHIJKLMNOP")
        assert scan_text("api_key = fks_" + "a1B2" * 20), "only the exact shape is exempt"

    @pytest.mark.asyncio
    async def test_the_owner_can_subscribe_to_refusals(self, monkeypatch):
        fired = []

        async def fire(_redis, event, payload, namespace):
            fired.append((event, payload["reason"], namespace))

        async def emit(*a, **k):
            fired.append(a[0])
        monkeypatch.setattr(webhooks, "fire_webhooks", fire)
        monkeypatch.setattr(main, "_replay_emit", emit)
        await vault_exchange.alerter(object())({"secret": "k", "reason": "wrong_host", "host": "evil.example"})
        import asyncio
        await asyncio.sleep(0)
        assert fired == ["vault_refused", ("vault.refused", "wrong_host", "default")]
        assert "vault.refused" in webhooks.VALID_EVENTS

    @pytest.mark.asyncio
    async def test_the_host_command_sets_the_password(self, monkeypatch):
        import redis.asyncio as aioredis

        from vault import admin
        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
        monkeypatch.setattr(aioredis, "from_url", lambda *a, **k: fake)
        await admin._set("correct horse battery")
        assert await human.unlock(fake, "correct horse battery", "dash")
