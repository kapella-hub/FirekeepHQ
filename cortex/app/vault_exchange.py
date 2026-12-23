"""What the vault's exchange needs from Cortex: which addresses it may dial, and how to raise an alert.

Kept out of vault/ because both lean on Cortex (the crawler's address guard, webhooks, replay), and
vault/ is a shared module that must not import app code.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from pathlib import Path
from typing import Any

from app.knowledge.crawler import _resolve_public_ips

logger = logging.getLogger(__name__)

WEBHOOK_EVENT = "vault.refused"
REPLAY_EVENT = "vault_refused"

# "Internal" means the owner's own network, not this machine and not the cloud provider's metadata
# service. 100.64/10 is where VPNs such as Tailscale live.
_INTERNAL = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7"))
_NEVER = tuple(ipaddress.ip_network(n) for n in (
    # Metadata services that sit inside the ranges above.
    "100.100.100.200/32", "192.0.0.192/32", "fd00:ec2::254/128",
    # IPv6 ways of writing an IPv4 address, which could be any of the refused ones.
    "::/96", "::ffff:0:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16"))


def own_networks(route: str = "/proc/net/route", inet6: str = "/proc/net/if_inet6") -> list:
    """The networks this container is plugged into: Redis, Neo4j and Qdrant are on them, unprotected."""
    found = []
    try:
        for line in Path(route).read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) > 7 and fields[2] == "00000000" and fields[7] != "00000000":
                dest, mask = (int.from_bytes(bytes.fromhex(fields[i]), "little") for i in (1, 7))
                found.append(ipaddress.ip_network((dest, bin(mask).count("1")), strict=False))
    except (OSError, ValueError):
        pass
    try:
        for line in Path(inet6).read_text().splitlines():
            fields = line.split()
            found.append(ipaddress.ip_network((int(fields[0], 16), int(fields[2], 16)), strict=False))
    except (OSError, ValueError, IndexError):
        pass
    return found


def _why_not_internal(raw: str, own: list, private_only: bool = False) -> str | None:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return "an address that cannot be read"
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if any(ip in net for net in (*own, *_NEVER)):
        return f"{ip} belongs to the Keep itself or its host"
    if any(ip in net for net in _INTERNAL):
        return None
    if ip.is_global and not ip.is_multicast:
        return f"{ip} is public, and this key may be sent unencrypted" if private_only else None
    return f"{ip} is not an internal or public address"


def _resolve_internal(host: str, port: int, private_only: bool) -> tuple[list[str], str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        return [], f"dns resolution failed: {exc}"
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    own = own_networks()
    for raw in addresses:
        if why := _why_not_internal(raw, own, private_only):
            return [], why
    return addresses, "" if addresses else "host resolved to no addresses"


async def resolve(host: str, port: int, internal: bool, private_only: bool = False) -> tuple[list[str], str]:
    """Addresses the exchange may dial for `host`. The caller dials these, never the name again.

    `private_only` is for an unencrypted connection: whatever the name says today, the key must not
    cross the internet in the clear."""
    if internal:
        return await asyncio.to_thread(_resolve_internal, host, port, private_only)
    return await asyncio.to_thread(_resolve_public_ips, f"https://{host}:{port}/")


def alerter(redis_client: Any):
    """Tell the owner: a replay event, and whatever webhook they subscribed to `vault.refused`."""
    async def alert(payload: dict) -> None:
        from app import main as _main
        from app import webhooks as _webhooks

        await _main._replay_emit(REPLAY_EVENT, session_id="unknown", agent_id="unknown",
                                 workspace_id=payload.get("workspace_id"), member_id=payload.get("member_id"),
                                 payload=payload, outcome="refused")
        if redis_client is not None:
            asyncio.create_task(_webhooks.fire_webhooks(redis_client, WEBHOOK_EVENT, payload, namespace="default"))

    return alert
