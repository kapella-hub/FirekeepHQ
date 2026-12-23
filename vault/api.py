"""Vault REST API — mounted on Cortex."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from auth import keys as auth_keys
from auth.middleware import require_any_scope
from corpus.store import KNOWN_DEX_IDS
from vault import activity, human, raw_reads, requests as notes, standins
from vault.presets import PRESETS
from vault.rules import RulesError, dex_of as _dex_of, parse_rules
from vault.store import (
    delete_secret,
    list_secrets,
    redis_client,
    retrieve_secret,
    set_rules,
    store_secret,
)

# Dex-prefixed vault keys (`maildex.<account>`) are MEMBER secrets, not
# administration: a mailbox app password belongs to the member who connected
# the mailbox, and the admin-only write posture (correct for ops secrets)
# would otherwise make every connector dex impossible without handing members
# admin. The corpus reserved-prefix pattern, applied to the vault: a key under
# `<dexid>.` is writable by a caller holding `dex:<dexid>` (every enrolled
# member, via the ceiling), and readable/deletable ONLY by the member who
# created it (or admin) — `vault:read` alone must never read a teammate's
# mail password, and listings hide other members' dex keys the same way
# corpus listings hide private source names. Found live on Maildex's first
# e2e (2026-08-19): `add` stored nothing because members could not write.


def _is_admin(identity: dict) -> bool:
    scopes = identity.get("scopes") or []
    return "admin" in scopes or "*" in scopes


logger = logging.getLogger(__name__)


class StoreSecretRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=200)
    value: str = Field(..., min_length=1, max_length=50000)
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    # Set up in the same step. Needs the vault unlocked unless it only locks.
    rules: dict[str, Any] | None = None
    # Refuse (409) when the name is taken, for a caller that means to add and not to replace.
    only_new: bool = False


class PasswordRequest(BaseModel):
    password: str = Field(..., max_length=1000)


class ChangePasswordRequest(BaseModel):
    old: str = Field(..., max_length=1000)
    new: str = Field(..., max_length=1000)


class RawReadsRequest(BaseModel):
    closed: bool


class StandInRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=200)
    seconds: int | None = None
    credential_id: str | None = Field(default=None, max_length=200)


class AskRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=200)
    reason: str = Field(default="", max_length=2000)
    host: str = Field(default="", max_length=300)


# Below this a value is likelier to be one a person made up. Such a value can be guessed whole, and a
# website that repeats what it is sent then confirms the guess (vault/scrub.py).
_SHORT = 16
_GUESSABLE = ("This value is short enough to guess. If the website lets you, replace it with a long random one.")


class SecretMetadata(BaseModel):
    key: str
    description: str | None
    category: str | None
    tags: list[str]
    created_at: str | None
    updated_at: str | None
    created_by: str | None
    rules: dict[str, Any] | None = None
    # protected | locked | readable | not_set_up | connector
    status: str | None = None
    warning: str | None = None


class SecretResponse(SecretMetadata):
    value: str


UNLOCK_HEADER = "X-Vault-Unlock"
_STATUS = {"web": "protected", "locked": "locked", "raw": "readable"}
_NEEDS_UNLOCK = "Unlock the vault first (Vault tab in the dashboard)."
_NO_PASSWORD = ("No vault password is set. On the Keep's own host run: "
                "deploy/firekeep-admin vault-password set")


def _described(secret: dict) -> dict:
    """The secret's metadata plus one word for how it is protected. Never the value."""
    out = {k: v for k, v in secret.items() if k != "value"}
    if _dex_of(str(secret.get("key") or "")):
        out["status"] = "connector"
    else:
        out["status"] = _STATUS.get((secret.get("rules") or {}).get("use"), "not_set_up")
    return out


def _redis():
    redis = redis_client()
    if redis is None:
        raise HTTPException(status_code=503, detail="Vault not initialized")
    return redis


async def _unlocked(request: Request, identity: dict) -> bool:
    return await human.is_unlocked(_redis(), request.headers.get(UNLOCK_HEADER), identity.get("credential_id"))


async def require_unlock(request: Request, identity: dict) -> None:
    """A person is present: they gave the vault password within the last ten minutes."""
    if await _unlocked(request, identity):
        return
    locked = await human.is_set(_redis())
    raise HTTPException(status_code=403 if locked else 409, detail=_NEEDS_UNLOCK if locked else _NO_PASSWORD,
                        headers={"X-Firekeep-Vault": "locked" if locked else "no-password"})


def create_vault_router(alert=None) -> APIRouter:
    """Create the vault management router.

    `alert` is called with a dict when something deserves the owner's attention.

    SCOPES ARE SPLIT, deliberately asymmetric:
      * READ  (GET /secrets, GET /secrets/{key}) -> "vault:read" OR "admin"
        Since 2026-12 the scope means "list and use": GET /secrets/{key} hands over
        a VALUE only as _raw_allowed says, whatever the scope. See
        docs/superpowers/specs/2026-12-22-stand-in-keys-design.md
      * WRITE (POST /secrets, DELETE /secrets/{key}) -> "admin" only

    Every route used to require "admin", and the teammate scope set minted by
    deploy/firekeep-admin carries no admin scope. So a teammate's agent asked to
    "deploy to my vps" could not read the credential it needed -- reproduced with
    a properly minted key: 403 "Insufficient scope: requires 'admin'". The only
    workaround was issuing admin keys, which also grants key-minting and every
    other secret. A read scope is strictly less exposure than that workaround.

    Retrieving a secret you were meant to have is ordinary work. Creating or
    destroying one is administration. The blast radii are not comparable, so the
    scopes are not either.
    """

    router = APIRouter(prefix="/vault", tags=["vault"])

    # admin for ordinary keys (creating a secret is administration, not use);
    # dex-prefixed keys are member-writable under the dex scope — see the
    # module note above.
    @router.post("/secrets")
    async def store_vault_secret(
        req: StoreSecretRequest,
        request: Request,
        identity: dict = Depends(
            require_any_scope("admin", *(f"dex:{d}" for d in sorted(KNOWN_DEX_IDS)))
        ),
    ) -> SecretMetadata:
        """Store an encrypted secret. Returns metadata only (no value)."""
        if not _is_admin(identity):
            dex = _dex_of(req.key)
            if dex is None:
                raise HTTPException(status_code=403, detail=(
                    "Insufficient scope: requires 'admin' — only keys under a "
                    "dex prefix (e.g. 'maildex.<id>') are member-writable"))
            if f"dex:{dex}" not in (identity.get("scopes") or []):
                raise HTTPException(status_code=403, detail=(
                    f"Insufficient scope: requires 'dex:{dex}' or 'admin'"))
            existing = await retrieve_secret(req.key)
            if existing is not None and existing.get("created_by") != identity.get("member_id"):
                # Another member's secret. Refusing the overwrite is what keeps
                # a teammate from swapping your mailbox password for theirs.
                raise HTTPException(status_code=403, detail=(
                    f"Secret '{req.key}' belongs to another member"))
        elif (dex := _dex_of(req.key)) and f"dex:{dex}" not in (identity.get("scopes") or []):
            # A connector key is readable by every device of the member who stored it. An agent that
            # talks its owner into saving an ordinary key under such a name would get it back raw.
            raise HTTPException(status_code=400, detail=(
                f"Names starting with '{dex}.' are reserved for {dex}. Choose another name."))
        rules = None
        if req.rules is not None:
            try:
                rules = parse_rules(req.rules, key=req.key, value=req.value)
            except RulesError as e:
                raise HTTPException(status_code=400, detail=str(e))
        if _is_admin(identity):
            opens = rules is not None and rules.use != "locked"
            exists = await _exists(req.key)
            if exists and req.only_new:
                raise HTTPException(status_code=409, headers={"X-Firekeep-Vault": "exists"},
                                    detail=f"'{req.key}' is already stored.")
            replaces = exists and await human.is_set(_redis())
            if opens or replaces:
                await require_unlock(request, identity)
        try:
            result = await store_secret(
                key=req.key,
                value=req.value,
                description=req.description,
                category=req.category,
                tags=req.tags,
                created_by=identity.get("member_id", "admin"),
                rules=rules.to_dict() if rules is not None else None,
            )
            await activity.record(_redis(), "stored", key=req.key, identity=identity)
            await notes.remove(_redis(), req.key)
            return SecretMetadata(**_described(result))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))

    @router.get("/secrets/{key}")
    async def get_vault_secret(
        key: str,
        request: Request,
        identity: dict = Depends(require_any_scope("vault:read", "admin")),
    ) -> SecretResponse:
        """Hand over a value, to a person or by the owner's exception, and record it."""
        try:
            result = await retrieve_secret(key)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))

        if result is None:
            raise HTTPException(status_code=404, detail=f"Secret '{key}' not found")
        if _dex_of(key) is not None and not _is_admin(identity)                 and result.get("created_by") != identity.get("member_id"):
            # vault:read must never read a teammate's connector secret; 404
            # rather than 403 so the route is no existence oracle at all.
            raise HTTPException(status_code=404, detail=f"Secret '{key}' not found")
        why = await _raw_allowed(result, request, identity)
        try:
            await activity.record(_redis(), why, key=key, identity=identity, required=True,
                                  agent=request.headers.get("x-agent-id"))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))
        return SecretResponse(**_described(result), value=result["value"])

    async def _exists(key: str) -> bool:
        try:
            return await retrieve_secret(key) is not None
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError:
            return True  # present but undecryptable (an old VAULT_KEY) is still present

    async def _raw_allowed(secret: dict, request: Request, identity: dict) -> str:
        """Why this caller may see the value, as an activity word, or an HTTPException."""
        key, use = secret["key"], (secret.get("rules") or {}).get("use")
        admin = _is_admin(identity)
        if _dex_of(key):
            # The member's own devices sign in to the mailbox themselves. The dashboard's key belongs
            # to the owner too, but it is reachable by anyone with its login, so it proves nothing.
            if not admin:
                return "connector_read"
        elif use == "raw":
            return "read_by_exception"
        elif use is None and not await raw_reads.closed(_redis()):
            if not admin or not await human.is_set(_redis()):
                return "read_unprotected"
        if admin:
            # As before this feature, but never for a secret its owner has since locked.
            if use is None and not await human.is_set(_redis()) and not await raw_reads.closed(_redis()):
                return "revealed"
            await require_unlock(request, identity)
            return "revealed"
        await activity.record(_redis(), "refused", key=key, identity=identity, reason="raw_read",
                              agent=request.headers.get("x-agent-id"))
        raise HTTPException(status_code=403, headers={"X-Firekeep-Vault": "protected"}, detail=(
            f"'{key}' is protected: its real value is never handed to an agent. "
            + ("Use a stand-in key: call vault_retrieve, or POST /vault/standins." if use == "web"
               else "Its owner has to set it up in the dashboard before it can be used.")))

    # admin for ordinary keys (destroying a credential is irreversible for
    # its holders); a dex key's owner may delete their own.
    @router.delete("/secrets/{key}")
    async def delete_vault_secret(
        key: str,
        request: Request,
        identity: dict = Depends(
            require_any_scope("admin", *(f"dex:{d}" for d in sorted(KNOWN_DEX_IDS)))
        ),
    ) -> dict[str, Any]:
        """Delete a secret by key."""
        if not _is_admin(identity):
            dex = _dex_of(key)
            if dex is None:
                # An ORDINARY key: the caller lacks authority categorically, and
                # saying so reveals nothing (403 regardless of existence). The
                # 404 below is reserved for dex keys, where "exists but is
                # another member's" must stay indistinguishable from "absent".
                raise HTTPException(status_code=403, detail=(
                    "Insufficient scope: requires 'admin' — only keys under a "
                    "dex prefix (e.g. 'maildex.<id>') are member-deletable"))
            owned = None
            if f"dex:{dex}" in (identity.get("scopes") or []):
                owned = await retrieve_secret(key)
            if owned is None or owned.get("created_by") != identity.get("member_id"):
                raise HTTPException(status_code=404, detail=f"Secret '{key}' not found")
        elif await human.is_set(_redis()) and await _exists(key):
            # Deleting and storing again would be a way to replace a value without the password.
            # Whoever only wants a secret out of use can lock it, which never needs one.
            await require_unlock(request, identity)
        try:
            success = await delete_secret(key)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))

        if not success:
            raise HTTPException(status_code=404, detail=f"Secret '{key}' not found")
        await activity.record(_redis(), "deleted", key=key, identity=identity,
                              agent=request.headers.get("x-agent-id"))
        return {"status": "deleted", "key": key}

    @router.get("/secrets")
    async def list_vault_secrets(
        identity: dict = Depends(require_any_scope("vault:read", "admin")),
        category: str | None = Query(default=None, max_length=200),
        limit: int = Query(default=50, ge=1, le=1000),
    ) -> dict[str, Any]:
        """List all secrets with metadata (no values)."""
        try:
            secrets = await list_secrets(category=category, limit=limit)
            if not _is_admin(identity):
                member = identity.get("member_id")
                secrets = [
                    s for s in secrets
                    if _dex_of(str(s.get("key") or "")) is None
                    or s.get("created_by") == member
                ]
            return {"secrets": [_described(s) for s in secrets], "count": len(secrets)}
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))

    admin_only = Depends(require_any_scope("admin"))
    any_user = Depends(require_any_scope("vault:read", "admin"))

    @router.put("/secrets/{key}/rules")
    async def put_rules(key: str, body: dict[str, Any], request: Request, identity: dict = admin_only
                        ) -> SecretMetadata:
        """Say what a secret may be used for. Locking one is never held up by a password."""
        try:
            secret = await retrieve_secret(key)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))
        if secret is None:
            raise HTTPException(status_code=404, detail=f"Secret '{key}' not found")
        try:
            rules = parse_rules(body, key=key, value=secret["value"])
        except RulesError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if rules.use != "locked":
            await require_unlock(request, identity)
        if not await set_rules(key, rules.to_dict()):
            raise HTTPException(status_code=404, detail=f"Secret '{key}' not found")
        await activity.record(_redis(), "rules_changed", key=key, identity=identity, use=rules.use,
                              hosts=", ".join(rules.hosts) or None)
        warning = _GUESSABLE if rules.use == "web" and len(secret["value"]) < _SHORT else None
        return SecretMetadata(**_described({**secret, "rules": rules.to_dict()}), warning=warning)

    @router.get("/status")
    async def status(request: Request, identity: dict = admin_only) -> dict[str, Any]:
        return {"password_set": await human.is_set(_redis()), "unlocked": await _unlocked(request, identity),
                "raw_reads_closed": await raw_reads.closed(_redis())}

    async def _wrong_password(error: human.PasswordError, identity: dict) -> HTTPException:
        """Every route that checks the password answers through here, so none is a quiet place to guess."""
        out = isinstance(error, human.LockedOut)
        if out or isinstance(error, human.WrongPassword):
            await activity.record(_redis(), "unlock_locked_out" if out else "unlock_failed", identity=identity)
        alarm = out or getattr(error, "alarm", False)
        if alarm and alert is not None and await activity.first_this_hour(_redis(), "unlock"):
            await alert({"secret": "", "reason": "wrong_vault_passwords", "host": "",
                         "member_id": identity.get("member_id"), "credential_id": identity.get("credential_id"),
                         "workspace_id": identity.get("workspace_id")})
        return HTTPException(status_code=429 if out else 403, detail=str(error))

    @router.post("/unlock")
    async def unlock(req: PasswordRequest, identity: dict = admin_only) -> dict[str, Any]:
        try:
            token = await human.unlock(_redis(), req.password, identity.get("credential_id") or "")
        except human.PasswordError as e:
            raise await _wrong_password(e, identity)
        await activity.record(_redis(), "unlocked", identity=identity)
        return {"token": token, "seconds": human.UNLOCK_SECONDS}

    @router.post("/lock")
    async def lock(identity: dict = admin_only) -> dict[str, str]:
        await human.lock_all(_redis())
        return {"status": "locked"}

    @router.post("/password")
    async def change_password(req: ChangePasswordRequest, identity: dict = admin_only) -> dict[str, str]:
        """Change it, knowing the old one. The first is set on the host: vault/admin.py."""
        try:
            await human.change(_redis(), req.old, req.new)
        except human.PasswordError as e:
            raise await _wrong_password(e, identity)
        await activity.record(_redis(), "password_changed", identity=identity)
        return {"status": "changed"}

    @router.post("/raw-reads")
    async def set_raw_reads(req: RawReadsRequest, request: Request, identity: dict = admin_only) -> dict[str, Any]:
        """Stop agents reading secrets that were never set up. Reopening needs a person."""
        if not req.closed:
            await require_unlock(request, identity)
        elif not await human.is_set(_redis()):
            # Closing without a password would leave nobody able to reveal anything.
            raise HTTPException(status_code=409, detail=_NO_PASSWORD)
        await raw_reads.put(_redis(), closed=req.closed)
        await activity.record(_redis(), "raw_reads_closed" if req.closed else "raw_reads_opened", identity=identity)
        return {"raw_reads_closed": req.closed}

    @router.get("/presets")
    async def presets(identity: dict = any_user) -> dict[str, Any]:
        return PRESETS

    @router.post("/standins")
    async def issue_stand_in(req: StandInRequest, request: Request, identity: dict = any_user) -> dict[str, Any]:
        """A stand-in for the calling device. Longer, or for another device: a person, unlocked."""
        credential, member = identity.get("credential_id") or "", identity.get("member_id") or ""
        seconds = req.seconds or standins.DEFAULT_SECONDS
        if seconds > standins.DEFAULT_SECONDS or (req.credential_id or credential) != credential:
            if not _is_admin(identity):
                raise HTTPException(status_code=403, detail="Only the owner can issue this, in the dashboard.")
            await require_unlock(request, identity)
        if req.credential_id and req.credential_id != credential:
            device = next((k for k in await auth_keys.list_keys(limit=1000)
                           if k["credential_id"] == req.credential_id and not k["ambiguous"]), None)
            if device is None:
                raise HTTPException(status_code=404, detail="No such device")
            credential, member = req.credential_id, ""
        try:
            secret = await retrieve_secret(req.key)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))
        teammates = _dex_of(req.key) and not _is_admin(identity) \
            and (secret or {}).get("created_by") != identity.get("member_id")
        if secret is None or teammates:  # GET /secrets/{key} does not say which either
            raise HTTPException(status_code=404, detail=f"Secret '{req.key}' not found")
        rules = secret.get("rules") or {}
        if rules.get("use") == "locked":
            raise HTTPException(status_code=403, detail=f"The owner has locked '{req.key}'.")
        if rules.get("use") != "web":
            # 409, not 403: the secret is there and simply has no stand-in. vault_retrieve goes on to
            # ask for the value, and GET /secrets/{key} decides that.
            raise HTTPException(status_code=409, detail=f"'{req.key}' is not set up for stand-in keys.")
        try:
            stand_in, expires = await standins.issue(
                _redis(), key=req.key, credential_id=credential, member_id=member,
                agent=request.headers.get("x-agent-id") or "", seconds=seconds)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        short = standins.short_id(stand_in)
        await activity.record(_redis(), "stand_in_issued", key=req.key, identity=identity, stand_in=short,
                              for_credential=credential, agent=request.headers.get("x-agent-id"))
        return {"stand_in": stand_in, "id": short, "expires": expires, "key": req.key,
                "hosts": rules["hosts"], "slot": rules["slot"]}

    @router.get("/standins")
    async def list_stand_ins(identity: dict = admin_only) -> dict[str, Any]:
        return {"stand_ins": await standins.listing(_redis())}

    @router.delete("/standins/{short}")
    async def cancel_stand_in(short: str, identity: dict = admin_only) -> dict[str, str]:
        if not await standins.cancel(_redis(), short):
            raise HTTPException(status_code=404, detail="No such stand-in")
        await activity.record(_redis(), "stand_in_cancelled", identity=identity, stand_in=short)
        return {"status": "cancelled"}

    @router.post("/requests")
    async def ask_for_secret(req: AskRequest, request: Request, identity: dict = any_user) -> dict[str, Any]:
        try:
            note = await notes.add(_redis(), key=req.key, reason=req.reason, host=req.host, identity=identity,
                                   agent=request.headers.get("x-agent-id") or "")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        await activity.record(_redis(), "requested", key=req.key, identity=identity, agent=note["agent"])
        return note

    @router.get("/requests")
    async def list_requests(identity: dict = admin_only) -> dict[str, Any]:
        return {"requests": await notes.listing(_redis())}

    @router.delete("/requests/{key}")
    async def dismiss_request(key: str, identity: dict = admin_only) -> dict[str, str]:
        if not await notes.remove(_redis(), key):
            raise HTTPException(status_code=404, detail="No such request")
        return {"status": "dismissed"}

    @router.get("/activity")
    async def list_activity(identity: dict = admin_only, limit: int = Query(default=100, ge=1, le=1000),
                            key: str | None = Query(default=None, max_length=200)) -> dict[str, Any]:
        return {"activity": await activity.recent(_redis(), limit=limit, key=key)}

    return router
