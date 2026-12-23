"""The vault password: the one thing here an agent does not have.

Every key and the dashboard's login can be within an agent's reach, so none of them proves a person
is present. Revealing a value, or changing what a secret may be used for, needs this as well.

There is no HTTP route that sets the first password. Whoever got there first would own the vault, and
an agent with the dashboard's login would get there first. `python -m vault.admin set-password`, run on
the Keep's own host, is the only way to set or reset it.

A right password gives a short-lived unlock token tied to the credential that asked. Wrong tries are
counted for the whole vault, not per credential: an attacker holding several credentials gets one
allowance, and the owner is told.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets

_PASSWORD = "vault:password"
_UNLOCK = "vault:unlock:"
_TRIES = "vault:unlock_tries"
_MISSES = "vault:unlock_misses"
MIN_CHARS = 10
UNLOCK_SECONDS = 600
MAX_TRIES = 5
LOCKOUT_SECONDS = 900
MANY_MISSES = 20  # in a day: someone who stays under MAX_TRIES each time


class PasswordError(ValueError):
    """The password cannot be accepted. The message is for a person."""


class WrongPassword(PasswordError):
    """A guess that missed. `alarm` when the owner should hear of it."""

    alarm = False


class LockedOut(PasswordError):
    """Too many wrong tries."""


def _digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=1, maxmem=2**26, dklen=32)


async def _hash(password: str, salt: bytes) -> str:
    return (await asyncio.to_thread(_digest, password, salt)).hex()


async def is_set(redis) -> bool:
    return bool(await redis.exists(_PASSWORD))


async def set_from_host(redis, password: str) -> None:
    """Set or reset without the old one. Call this only from the host's own command."""
    _check_new(password)
    salt = secrets.token_bytes(16)
    await redis.set(_PASSWORD, f"{salt.hex()}:{await _hash(password, salt)}")
    await redis.delete(_TRIES)
    await lock_all(redis)


async def change(redis, old: str, new: str) -> None:
    _check_new(new)
    await _verify(redis, old)
    await set_from_host(redis, new)


def _check_new(password: str) -> None:
    if len(password) < MIN_CHARS or len(password) > 1000:
        raise PasswordError(f"use at least {MIN_CHARS} characters")


async def _verify(redis, password: str) -> None:
    # Counted BEFORE the slow check: parallel guesses must not all be let through while the first
    # one is still being hashed.
    tries = await redis.incr(_TRIES)
    if tries == 1 or await redis.ttl(_TRIES) < 0:
        await redis.expire(_TRIES, LOCKOUT_SECONDS)
    if tries > MAX_TRIES:
        raise LockedOut("too many wrong tries; wait 15 minutes")
    stored = await redis.get(_PASSWORD)
    if not stored:
        raise PasswordError("no vault password is set yet")
    salt, _, expected = stored.partition(":")
    if not hmac.compare_digest(await _hash(password[:1000], bytes.fromhex(salt)), expected):
        # Not cleared by a right password: the owner's own unlock must not hide someone else's guessing.
        misses = await redis.incr(_MISSES)
        if misses == 1 or await redis.ttl(_MISSES) < 0:
            await redis.expire(_MISSES, 86400)
        wrong = WrongPassword("that is not the vault password")
        wrong.alarm = tries >= MAX_TRIES or misses % MANY_MISSES == 0
        raise wrong
    await redis.delete(_TRIES)


async def unlock(redis, password: str, credential_id: str) -> str:
    if not credential_id:
        raise PasswordError("this caller has no identity to unlock the vault for")
    await _verify(redis, password)
    token = secrets.token_urlsafe(32)
    await redis.set(_UNLOCK + hashlib.sha256(token.encode()).hexdigest(), credential_id, ex=UNLOCK_SECONDS)
    return token


async def is_unlocked(redis, token: str | None, credential_id: str | None) -> bool:
    if not token or not credential_id:
        return False
    owner = await redis.get(_UNLOCK + hashlib.sha256(token.encode()).hexdigest())
    return owner is not None and hmac.compare_digest(owner, credential_id)


async def lock_all(redis) -> None:
    async for name in redis.scan_iter(f"{_UNLOCK}*", count=100):
        await redis.delete(name)
