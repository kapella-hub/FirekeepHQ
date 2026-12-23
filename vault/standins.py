"""Stand-in keys: a random string that means "use secret X", worthless anywhere but at the Keep.

Redis holds only the hash. A stand-in answers to the one credential it was issued to, so a copy that
leaks into a commit or a prompt needs that device's own credential as well.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

PREFIX = "fks_"
_KEY = "vault:standin:"
DEFAULT_SECONDS = 12 * 3600
MAX_SECONDS = 90 * 86400
# Remembered this long after expiry, so "expired" and "never existed" get different answers.
_REMEMBER = 86400


class StandInError(Exception):
    """Refused. `reason` is a fixed word; `known` is the record when there is one."""

    def __init__(self, reason: str, known: dict | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.known = known


def _name(stand_in: str) -> str:
    return _KEY + hashlib.sha256(stand_in.encode("utf-8", "surrogatepass")).hexdigest()


def short_id(stand_in: str) -> str:
    """Names one stand-in in a log without being it."""
    return hashlib.sha256(stand_in.encode("utf-8", "surrogatepass")).hexdigest()[:12]


async def issue(redis, *, key: str, credential_id: str, member_id: str, agent: str = "",
                seconds: int = DEFAULT_SECONDS) -> tuple[str, int]:
    """Returns the stand-in and when it expires (unix seconds)."""
    if not credential_id:
        raise ValueError("a stand-in must belong to a credential")
    if not 60 <= seconds <= MAX_SECONDS:
        raise ValueError("a stand-in lasts from a minute to 90 days")
    stand_in = PREFIX + secrets.token_urlsafe(32)
    expires = int(time.time()) + seconds
    await redis.set(_name(stand_in), json.dumps({
        "secret": key, "credential_id": credential_id, "member_id": member_id,
        "agent": agent[:200], "expires": expires,
    }), ex=seconds + _REMEMBER)
    return stand_in, expires


async def resolve(redis, stand_in: str, credential_id: str) -> dict:
    """The record, or StandInError: unknown, other_device, expired."""
    raw = await redis.get(_name(stand_in)) if stand_in.startswith(PREFIX) and len(stand_in) < 200 else None
    if raw is None:
        raise StandInError("unknown")
    record = json.loads(raw)
    if not credential_id or not secrets.compare_digest(record["credential_id"], credential_id):
        raise StandInError("other_device", record)
    if record["expires"] <= time.time():
        raise StandInError("expired", record)
    return record


async def listing(redis) -> list[dict]:
    """Every live stand-in, named by short id. Soonest to expire last."""
    rows = []
    async for name in redis.scan_iter(f"{_KEY}*", count=200):
        raw = await redis.get(name)
        record = json.loads(raw) if raw else None
        if record and record["expires"] > time.time():
            rows.append({"id": name.removeprefix(_KEY)[:12], **record})
    return sorted(rows, key=lambda r: -r["expires"])


async def cancel(redis, short: str) -> bool:
    if len(short) != 12 or any(c not in "0123456789abcdef" for c in short):
        return False
    return bool([await redis.delete(n) async for n in redis.scan_iter(f"{_KEY}{short}*", count=200)])
