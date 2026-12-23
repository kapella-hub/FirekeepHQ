"""What happened to each secret, for the person who owns it.

Never a value, never a stand-in, never a query string (services put tokens there). Some entries are
REQUIRED before the thing itself may happen: handing over a value, and sending a request that carries
one. `record(..., required=True)` raises when it cannot write. An entry made only afterwards could be
avoided: a caller that hangs up at the right moment has had its request acted on and left no trace.

Each secret has its own capped list for each kind of entry. In a shared one, an agent could read one
secret and then another a few thousand times, and push out the record of the first.
"""
from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

_LIST = "vault:activity:"
_LISTS = "vault:activity_lists"
_ALERTED = "vault:alerted:"
_OUTCOME = "outcome"  # not shown by itself: how a "used" entry ended
KEEP = 2000  # per secret and kind
_KEEP_SECONDS = 400 * 86400  # after the last entry


def _clean(value: object, limit: int = 200) -> str:
    text = "".join(ch for ch in str(value) if ch.isprintable())
    # The end of a long path says as much as its beginning.
    return text if len(text) <= limit else f"{text[:limit - 60]}…{text[-59:]}"


async def record(redis, kind: str, *, key: str = "", identity: dict | None = None, required: bool = False,
                 **details) -> str:
    """Returns a name for the entry, for `outcome`."""
    identity = identity or {}
    row = {
        "id": secrets.token_hex(8),
        "at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "what": kind,
        "secret": _clean(key),
        "member_id": _clean(identity.get("member_id") or ""),
        "credential_id": _clean(identity.get("credential_id") or ""),
        **{name: value if isinstance(value, (int, bool)) else _clean(value)
           for name, value in details.items() if value is not None},
    }
    try:
        await _push(redis, f"{kind}:{row['secret']}", row)
    except Exception as exc:
        if required:
            raise RuntimeError("the vault could not record this, so it was not done") from exc
        logger.error("vault activity not recorded (%s): %s", kind, type(exc).__name__)
    return row["id"]


async def outcome(redis, entry: str, *, key: str, **details) -> None:
    """How the recorded use ended: a status, or the reason there was no answer."""
    try:
        await _push(redis, f"{_OUTCOME}:{_clean(key)}",
                    {"id": entry, **{name: value for name, value in details.items() if value is not None}})
    except Exception as exc:
        logger.error("vault activity not completed: %s", type(exc).__name__)


async def _push(redis, name: str, row: dict) -> None:
    pipe = redis.pipeline()
    pipe.sadd(_LISTS, name)
    pipe.lpush(_LIST + name, json.dumps(row))
    pipe.ltrim(_LIST + name, 0, KEEP - 1)
    pipe.expire(_LIST + name, _KEEP_SECONDS)
    await pipe.execute()


async def recent(redis, *, limit: int = 100, key: str | None = None) -> list[dict]:
    """Newest first, everything together."""
    names = sorted(n for n in await redis.smembers(_LISTS) if key is None or n.partition(":")[2] == key)
    pipe = redis.pipeline()
    for name in names:
        # Answers come in their own order, so the newest few may not belong to the newest uses.
        pipe.lrange(_LIST + name, 0, KEEP - 1 if name.startswith(_OUTCOME + ":") else limit - 1)
    rows, ends = [], {}
    for name, found in zip(names, await pipe.execute() if names else []):
        for row in map(json.loads, found):
            if name.startswith(_OUTCOME + ":"):
                ends[row["id"]] = row
            else:
                rows.append(row)
    rows = sorted(rows, key=lambda r: r["at"], reverse=True)[:limit]
    return [{**row, **ends.get(row["id"], {})} for row in rows]


async def first_this_hour(redis, *parts: str) -> bool:
    """True once an hour per combination, so a loop cannot flood the owner with alerts."""
    return bool(await redis.set(_ALERTED + ":".join(parts), "1", nx=True, ex=3600))
