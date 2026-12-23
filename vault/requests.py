"""Notes from agents asking a person to add a secret. A note never holds a value.

Everything in one is an agent's claim, including the website it names: a tricked agent could name a
lookalike. The dashboard shows it as a claim and leaves the website field for the person to fill in.
"""
from __future__ import annotations

import json
import re
import time

from vault.rules import dex_of

_HASH = "vault:requests"
MAX_OPEN = 50
KEEP_SECONDS = 7 * 86400
_NAME_RE = re.compile(r"[a-zA-Z0-9\-_.]{1,200}\Z")


def _text(value: object, limit: int) -> str:
    return "".join(ch for ch in str(value or "") if ch.isprintable())[:limit]


async def add(redis, *, key: str, reason: str, host: str, identity: dict, agent: str) -> dict:
    if not _NAME_RE.match(key):
        raise ValueError("a name uses only letters, digits, dots, hyphens and underscores")
    if dex_of(key):
        raise ValueError(f"names starting with {dex_of(key)}. are reserved for {dex_of(key)}")
    waiting = {r["key"] for r in await listing(redis)}
    if key not in waiting and len(waiting) >= MAX_OPEN:
        raise ValueError("too many requests are already waiting for the owner")
    note = {"key": key, "reason": _text(reason, 500), "claimed_host": _text(host, 253),
            "agent": _text(agent, 200), "member_id": identity.get("member_id") or "", "at": int(time.time())}
    await redis.hset(_HASH, key, json.dumps(note))
    return note


async def listing(redis) -> list[dict]:
    notes = [json.loads(v) for v in (await redis.hgetall(_HASH)).values()]
    old = [n["key"] for n in notes if n["at"] < time.time() - KEEP_SECONDS]
    if old:
        await redis.hdel(_HASH, *old)
    return sorted((n for n in notes if n["key"] not in old), key=lambda n: -n["at"])


async def remove(redis, key: str) -> bool:
    return bool(await redis.hdel(_HASH, key))
