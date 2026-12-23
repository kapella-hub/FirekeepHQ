"""Whether agents may still read secrets nobody has set up.

A new install starts closed. An install that already holds secrets starts open, because agents depend
on those reads today and an update must not break them overnight; its owner closes it from the
dashboard. Setting up or locking one secret closes that one at once, whichever way this stands.
"""
from __future__ import annotations

_FLAG = "vault:raw_reads"
_INDEX = "vault:secret_index"


async def decide_once(redis) -> bool:
    """Called at startup. Returns whether raw reads are closed. Only the first call decides."""
    existing = await redis.zcard(_INDEX)
    await redis.set(_FLAG, "open" if existing else "closed", nx=True)
    return await closed(redis)


async def closed(redis) -> bool:
    """Anything but an explicit "open" is closed, a missing flag included."""
    return await redis.get(_FLAG) != "open"


async def put(redis, *, closed: bool) -> None:
    await redis.set(_FLAG, "closed" if closed else "open")
