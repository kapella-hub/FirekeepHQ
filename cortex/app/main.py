"""FirekeepCortex FastAPI application.

Memory-as-a-Service layer providing persistent cognitive memory for LLM agents.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

import httpx
import redis.asyncio
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.contradiction import detect_and_supersede
from app.dashboard import create_dashboard_router
from app.db.graph import Neo4jClient
from app.db.vector import VectorClient
from app.embedding_admin import create_embedding_router
from app.engine.rag import RAGEngine
from app.lifecycle import create_lifecycle_router
from app.migration_gate import require_not_frozen
from auth.middleware import require_any_scope, require_scope
from auth.principal import (
    DELEGATED_WRITE_SCOPE,
    DelegatedAttributionError,
    delegated_attribution,
    has_delegated_attribution_headers,
    request_attribution,
)
from app.ops import create_ops_router
from app.ops_backups import create_ops_backups_router
from app.exceptions import (
    GraphConnectionError,
    LLMExtractionError,
    FirekeepCortexError,
    StreamIngestionError,
    VectorStoreError,
)
from app.models import (
    ActionLog,
    ContextQuery,
    ErrorDetail,
    FeedbackRequest,
    FeedbackResponse,
    GenericEventIngest,
    HandoffRequest,
    HealthResponse,
    LearnResponse,
    RecallResponse,
    ServiceStatus,
    StreamResponse,
)
from app.engine.rag import synthesize_memories
from app.projects import canonical_project
from app.stats import create_stats_router
from app.streaming import create_streaming_router
from app.transfer import create_transfer_router
from app.version import get_version_info, VERSION
from app.webhooks import create_webhook_router, fire_webhooks

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)
logger = logging.getLogger(__name__)

# Core memory routes declare the scope they exercise (2026-10-01). Before this
# they were reachable by ANY valid key -- a `session:write`-only relay key could
# recall the deployment owner's memory and write into it. `admin` rides along
# for the reason recorded in docs/guides/replay-evals-patterns.md: only "*" is a
# superset in `scopes_allow`, and a literal ["admin"] key must not lose a route
# it could always reach.
_MEMORY_READ = Depends(require_any_scope("memory:read", "admin"))
_MEMORY_WRITE = Depends(require_any_scope("memory:write", "admin"))

MAX_BATCH_SIZE = 100

# ---------------------------------------------------------------------------
# Replay emitter (fire-and-forget trace events)
# ---------------------------------------------------------------------------

_replay_initialized = False

# One-time warning flag for the session_touched_check stub
_session_touched_check_warned = False


async def _ensure_replay() -> None:
    global _replay_initialized
    if _replay_initialized:
        return
    _replay_initialized = True
    try:
        from replay.emitter import init_emitter
        await init_emitter()
        logger.info("Replay emitter initialized for Cortex")
    except Exception as exc:
        logger.warning("Replay emitter init FAILED: %s", exc)


async def _replay_emit(event_type: str, session_id: str, agent_id: str, payload: dict, **kwargs) -> None:
    try:
        await _ensure_replay()
        from replay.emitter import emit
        # Every Cortex request-path emit funnels through here with the verified
        # writer stamped. A writer that names a session it does not own (the
        # session id is client telemetry) gets its event filed under "unknown"
        # instead, so it cannot skew that session's eval/OWM/pattern inputs
        # (docs/THREAT-MODEL.md §5.16; app/session_owner.py).
        from app.session_owner import attributable_session_id
        session_id = await attributable_session_id(
            session_id,
            workspace_id=kwargs.get("workspace_id"),
            member_id=kwargs.get("member_id"),
            event_type=event_type,
        )
        await emit(event_type, session_id, agent_id, payload, **kwargs)
    except Exception as exc:
        logger.warning("Replay emit failed for %s: %s", event_type, exc)


def _raw_top_score(sources) -> float | None:
    """Best PRE-normalization relevance among recall sources, or None.

    WHY THIS EXISTS. `RecallResponse.score` is `max()` over per-entry scores
    that `engine/rag.py::_min_max_normalize` has already rescaled, and that
    function sets the best entry in the set to exactly 1.0 by construction. So
    the field is 1.0 whenever ANY result survives, no matter how poor the match.
    Measured on the live deployment 2026-08-06 -- "how do I deploy to the VPS",
    "what is the qdrant collection name", and a deliberate nonsense query about
    knitting patterns all returned `score: 1.0`, top source 1.0.

    That made `memory_freshness_at_recall` -- documented as "a proxy for memory
    freshness, stale memories tend to score lower" -- pinned at 1.0 and
    incapable of reporting staleness, which is its only job.

    `raw_score` is stamped into each entry's metadata before normalization
    (cosine for vector entries, the weighted jaccard/distance blend for graph
    ones). This mirrors the identical fix already made for the recall confidence
    band in `_format_markdown`, whose comment states the principle: a band that
    cannot come out low is not a band. Entries without `raw_score` (resolution
    bonuses, which carry a sentinel 1.2) are SKIPPED rather than counted, so
    they cannot prop the value up -- same rule, same reason.

    Returns None when nothing carries a raw score, so a reader can tell "no
    signal" from "a real 0.0". Never raises: this runs inside the recall hot
    path's best-effort telemetry, where a malformed payload must not fail a
    recall that already succeeded.
    """
    try:
        real = []
        for s in sources or []:
            meta = getattr(s, "metadata", None)
            if not isinstance(meta, dict):
                continue
            rs = meta.get("raw_score")
            if rs is None:
                continue
            try:
                real.append(float(rs))
            except (TypeError, ValueError):
                continue
        return round(max(real), 4) if real else None
    except Exception:
        return None


async def _bump_untagged_counter(redis_client: redis.asyncio.Redis, session_id: str) -> None:
    """Increment the daily untagged-call counter when session_id is missing or 'unknown'.

    Surfaces session_id discipline failures via the briefing without reversing
    the multi-tenant guard in mcp_server._resolve_identity.
    """
    if session_id and session_id != "unknown":
        return
    try:
        key = f"cortex:untagged_calls:{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        await redis_client.incr(key)
        await redis_client.expire(key, 86400 * 3)  # 3-day retention
    except Exception as exc:
        logger.warning("Untagged counter bump failed: %s", exc)


_RECALL_STORES = ("vector", "graph", "both")
_RECALL_STORE_MIX_RETENTION_DAYS = 35


def _store_counts(stores) -> dict[str, int]:
    """How many RETURNED recall rows came from each leg.

    "graph" is a row only the graph leg produced; "both" is a vector memory
    the graph leg matched and boosted (engine/rag.py::_merge_and_boost). Either
    is the graph leg changing what the caller saw — the question the
    2026-09-30 LongMemEval legs could answer only for a bench store (zero
    graph rows in 2,000 recalls) and this counter answers for real traffic.
    """
    counts = {s: 0 for s in _RECALL_STORES}
    for store in stores:
        if store in counts:
            counts[store] += 1
    return counts


async def _bump_recall_store_mix(
    redis_client: redis.asyncio.Redis,
    counts: dict[str, int],
    budget_bound: bool = False,
) -> None:
    """Add one recall's per-leg row counts to today's store-mix hash.

    A daily hash rather than a replay-stream scan, for the same reason
    `_bump_untagged_counter` is: the readout (`GET /admin/recall-store-mix`)
    then costs N HGETALLs instead of an XRANGE over every event. Never raises.

    `budget_bound` marks a recall whose returned context reached its
    token_budget. On the 2026-10-01 LongMemEval sweep the 600-token default,
    not top_k, capped evidence coverage at ~0.70 for every top_k from 3 to 8 —
    but those memories are long chat turns. This is the production check of
    whether short agent-written memories hit the same ceiling.
    """
    try:
        key = f"cortex:recall_store_mix:{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        pipe = redis_client.pipeline()
        pipe.hincrby(key, "recalls", 1)
        if counts.get("graph") or counts.get("both"):
            pipe.hincrby(key, "recalls_with_graph", 1)
        if budget_bound:
            pipe.hincrby(key, "recalls_budget_bound", 1)
        for store, n in counts.items():
            if n:
                pipe.hincrby(key, f"rows_{store}", n)
        pipe.expire(key, 86400 * _RECALL_STORE_MIX_RETENTION_DAYS)
        await pipe.execute()
    except Exception as exc:
        logger.warning("Recall store-mix bump failed: %s", exc)


MAX_REQUEST_BODY_BYTES = 10 * 1024 * 1024  # 10 MB

# Health check cache (10-second TTL to reduce backend probing)
_health_cache: HealthResponse | None = None
_health_cache_time: datetime | None = None
_HEALTH_CACHE_TTL_SECONDS = 10.0
_health_lock = asyncio.Lock()

# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------

limiter = Limiter(key_func=get_remote_address)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


_ENABLE_AUTH_HINT = (
    " To enable: set AUTH_ENABLED=true in .env, restart, and send the admin "
    "key as X-API-Key. deploy/bootstrap-keys.sh (run by install.sh/update.sh) "
    "mints that key and prints it exactly once."
)


def _admin_surface_disabled_router(prefix: str, tag: str, reason: str):
    """A stand-in router that 503s every path under `prefix` with `reason`.

    Mounted in place of an admin-only router when auth is disabled. It exists
    so the refusal is SELF-EXPLANATORY: a bare 404 on /vault/secrets looks like
    a broken deployment and sends the operator hunting through logs, whereas
    this says which setting turned the surface off and what to do about it.
    """
    from fastapi import APIRouter

    router = APIRouter(prefix=prefix, tags=[tag])

    @router.api_route(
        "/{_unused:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    async def _refuse(_unused: str) -> None:
        raise HTTPException(status_code=503, detail=reason + _ENABLE_AUTH_HINT)

    return router


def _register_admin_surface_routers(app: FastAPI) -> None:
    """Mount /auth/* and /vault/* — but only when auth enforcement is on.

    DEFENCE IN DEPTH (audit blocker 7). Both routers are admin-only via
    require_scope("admin"), and with auth off no caller can hold that scope any
    more (auth/keys.py ANONYMOUS_SCOPES). That alone closes the hole. Refusing
    to mount them as well closes it a SECOND time, so a regression in the
    anonymous scope set — the exact regression that leaked 12 real secrets —
    cannot by itself re-expose decrypted secret reads and API-key minting.

    Enabled-ness comes from AuthSettings (env var AUTH_ENABLED), the same truth
    build_auth_middleware reads — NOT keys._AUTH_ENABLED, which is process
    state only init_auth() writes. The two agree in production (the lifespan
    derives its init_auth(enabled=...) argument from this same settings object,
    a few lines earlier), but AuthSettings is the one that answers correctly for
    a caller that has not run the lifespan at all.

    Split out of _register_feature_routers so the branch is directly callable:
    a test can mount it on a bare app and observe what it actually serves,
    rather than asserting about the source text.
    """
    from auth.config import get_auth_settings as _auth_cfg

    if _auth_cfg().ENABLED:
        # Auth endpoints (/auth/*) — init happens in lifespan (async), registration here (sync)
        # Both mounts below fall back to the SAME 503 stand-in the disabled
        # branch uses, rather than logging a warning and moving on.
        #
        # The old behaviour left a bare 404 on every /auth/* and /vault/* path
        # if the router failed to construct — indistinguishable from a typo, a
        # wrong port, or an old build, with the only explanation in a log line
        # nobody reads until they already suspect the answer. Meanwhile the
        # auth-OFF branch below went to real trouble to explain itself. The
        # default is now auth-ON, so the branch with no legibility became the
        # one nearly everyone runs.
        #
        # Not a hard raise: a broken vault must not take the whole API down
        # when memory, sessions and coordination are unaffected. Fail loud on
        # the surface that is actually missing, and only there.
        try:
            from auth.api import create_auth_router
            app.include_router(create_auth_router())
            logger.info("Auth router registered at /auth/*")
        except Exception as exc:
            logger.error("Auth router FAILED to register: %s", exc, exc_info=True)
            app.include_router(_admin_surface_disabled_router(
                "/auth", "auth",
                f"API-key management (/auth/*) failed to start: {exc}. This is a "
                f"fault, not a configuration choice — auth enforcement IS enabled. "
                f"Check the cortex-api logs for the traceback.",
            ))

        # Vault endpoints (/vault/*)
        try:
            from app.vault_exchange import alerter, resolve
            from vault.api import create_vault_router
            from vault.config import get_vault_settings
            from vault.exchange import create_exchange_router
            alert = alerter(getattr(app.state, "redis_client", None))
            app.include_router(create_vault_router(alert=alert))
            app.include_router(create_exchange_router(
                resolve=resolve, alert=alert, max_body=get_vault_settings().OUT_MAX_BODY_BYTES))
            logger.info("Vault router registered at /vault/*, exchange at /out/*")
        except Exception as exc:
            logger.error("Vault router FAILED to register: %s", exc, exc_info=True)
            app.include_router(_admin_surface_disabled_router(
                "/vault", "vault",
                f"The secrets vault (/vault/*) failed to start: {exc}. This is a "
                f"fault, not a configuration choice — auth enforcement IS enabled. "
                f"Check the cortex-api logs for the traceback.",
            ))
        return

    app.include_router(_admin_surface_disabled_router(
        "/auth", "auth",
        "API-key management (/auth/*) is disabled because auth enforcement is "
        "off (AUTH_ENABLED=false). Minting and listing keys is an admin "
        "operation, and with no auth there is no admin — serving it here would "
        "hand key creation to any caller who can reach this port.",
    ))
    app.include_router(_admin_surface_disabled_router(
        "/vault", "vault",
        "The secrets vault (/vault/*) is disabled because auth enforcement is "
        "off (AUTH_ENABLED=false). These routes return DECRYPTED secret values "
        "and are admin-only; with no auth there is no admin.",
    ))
    logger.warning(
        "AUTH_ENABLED=false — /auth/* and /vault/* are NOT served (they are "
        "admin-only, and with no auth there is no admin). Set AUTH_ENABLED=true "
        "and restart to use them."
    )


def _register_feature_routers(app: FastAPI) -> None:
    """Register all feature routers with the app. Called during lifespan startup."""
    # Enrollment must exist even when AUTH_ENABLED=false so it can explain why
    # no credential can be issued. Only its exact public redeem/anchor paths
    # bypass the global key middleware; invite management remains admin-scoped.
    from app.enroll.api import create_enroll_router
    app.include_router(create_enroll_router(limiter=limiter))
    from app.members.api import create_members_router
    app.include_router(create_members_router(
        redis_client=app.state.auth_redis,
        workspace=app.state.workspace,
    ))

    app.include_router(create_dashboard_router(
        graph=app.state.graph_client,
        vector=app.state.vector_client,
        redis_client=app.state.redis_client,
    ))
    app.include_router(create_webhook_router(app.state.redis_client))
    app.include_router(create_stats_router(
        graph=app.state.graph_client,
        vector=app.state.vector_client,
        redis_client=app.state.redis_client,
    ))
    app.include_router(create_transfer_router(
        graph=app.state.graph_client,
        vector=app.state.vector_client,
    ))
    app.include_router(create_streaming_router(
        rag_engine=app.state.rag_engine,
        graph=app.state.graph_client,
        vector=app.state.vector_client,
    ))
    app.include_router(create_embedding_router(app.state.vector_client))
    app.include_router(create_lifecycle_router(
        graph=app.state.graph_client,
        vector=app.state.vector_client,
        redis_client=app.state.redis_client,
    ))
    app.include_router(create_ops_router())
    # Backup status (member) + download (admin), over the read-only ./backups
    # mount. Unconditional: the status half is what makes a stale or missing
    # backup visible in doctor and on the dashboard, and a visibility feature
    # behind a flag is off exactly on the deployments that needed it.
    app.include_router(create_ops_backups_router())

    _register_admin_surface_routers(app)

    # Corpus — Business Knowledge Graph
    try:
        from corpus.api import create_corpus_router
        app.include_router(create_corpus_router())
        logger.info("Corpus router registered at /corpus/*")
    except Exception as exc:
        logger.warning("Corpus router not registered (non-critical): %s", exc)

    # Knowledge Ingestion — docs->skills orchestration (SP2)
    if get_settings().KNOWLEDGE_ENABLED:
        try:
            from app.knowledge.api import create_knowledge_router
            app.include_router(create_knowledge_router())
            logger.info("Knowledge router registered at /knowledge/*")
        except Exception as exc:
            logger.warning("Knowledge router not registered (non-critical): %s", exc)
    else:
        logger.info("Knowledge router disabled (KNOWLEDGE_ENABLED=false)")

    # Decision Board — global-knowledge board homework (SP4)
    if get_settings().DECISION_ENABLED:
        try:
            from app.decision.api import create_decision_router
            app.include_router(create_decision_router())
            logger.info("Decision router registered at /decision")
        except Exception as exc:
            logger.warning("Decision router not registered (non-critical): %s", exc)
    else:
        logger.info("Decision router disabled (DECISION_ENABLED=false)")

    # Collectors — living-knowledge-sync status API (SP3)
    if get_settings().COLLECTORS_ENABLED:
        from app.collectors.api import create_collectors_router
        app.include_router(create_collectors_router())
        logger.info("Collectors router registered at /collectors")

    # Dreaming — consolidation pass status API. Round 1 is additive-only
    # (nothing is archived); disabled by default (DREAM_ENABLED=false).
    if get_settings().DREAM_ENABLED:
        from app.dreams.api import create_dreams_router
        app.include_router(create_dreams_router())
        logger.info("Dreams router registered at /dreams")

    # Living Procedures — per-skill rollup, execution receipts, proposal
    # dismissal. Same conditional-mount precedent: a disabled deploy 404s
    # rather than serving a disabled-shaped body.
    #
    # The clients are passed as CLOSURES over app.state rather than captured
    # values, matching the gateway's ProcedureObserver wiring above: this
    # function runs inside the lifespan, but a client replaced later must be
    # picked up rather than pinned at registration time.
    if get_settings().PROCEDURE_ENABLED:
        try:
            from app.procedures.api import create_procedures_router

            app.include_router(create_procedures_router(
                get_redis=lambda: app.state.redis_client,
                get_vector=lambda: app.state.vector_client,
                settings_fn=get_settings,
            ))
            logger.info("Procedures router registered at /procedures")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Procedures router not registered: %s", exc)

    # Knowledge Autopilot round 1 (docs/guides/knowledge-autopilot.md): the
    # operator's exception inbox + digest. Unconditional — it is a read-model
    # over stores that all exist on every deployment; sections degrade
    # individually inside the router. The replay Redis is a SEPARATE closure:
    # the eval DLQ lives only on app.state.replay_redis, and handing the main
    # client here would make that section silently always-empty.
    try:
        from app.autopilot.api import create_autopilot_router

        app.include_router(create_autopilot_router(
            get_redis=lambda: app.state.redis_client,
            get_replay_redis=lambda: app.state.replay_redis,
            get_vector=lambda: app.state.vector_client,
            settings_fn=get_settings,
        ))
        logger.info("Autopilot router registered at /autopilot")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Autopilot router not registered: %s", exc)

    # Audit endpoints (/audit/*) — replay:read, member-scoped for non-admins.
    try:
        from app.audit import create_audit_router

        app.include_router(create_audit_router(lambda: app.state.replay_redis))
        logger.info("Audit router registered at /audit/*")
    except Exception as exc:
        logger.warning("Audit router not registered (non-critical): %s", exc)

    # Auto-Evals endpoints (/evals/*)
    try:
        from app.evals.api import create_evals_router

        def _get_replay_redis_for_evals():
            return app.state.replay_redis

        app.include_router(create_evals_router(_get_replay_redis_for_evals))
        logger.info("Evals router registered at /evals/*")
    except Exception as exc:
        logger.warning("Evals router not registered (non-critical): %s", exc)

    # Pattern Engine endpoints (/patterns/*)
    try:
        from app.patterns.api import create_patterns_router

        def _get_replay_redis_for_patterns():
            return app.state.replay_redis

        app.include_router(create_patterns_router(_get_replay_redis_for_patterns))
        logger.info("Patterns router registered at /patterns/*")
    except Exception as exc:
        logger.warning("Patterns router not registered: %s", exc)

    # Policy Engine endpoints (/policy/*)
    try:
        from app.policy.api import create_policy_router
        from app.policy.engine import PolicyEngine
        from app.policy.rules import (
            FileRiskRule, LeaseRule, PathDenyRule,
            PredictionConfidenceRule, RecentFailureRule, SessionHealthRule,
        )

        settings = get_settings()
        deny_patterns = [
            p.strip() for p in getattr(settings, "POLICY_DENY_PATHS", "").split(",") if p.strip()
        ] if getattr(settings, "POLICY_DENY_PATHS", "") else []

        def _get_replay_redis_for_policy():
            return app.state.replay_redis

        policy_engine = PolicyEngine(rules=[
            LeaseRule(),
            PathDenyRule(deny_patterns=deny_patterns),
            FileRiskRule(get_replay_redis=_get_replay_redis_for_policy),
            SessionHealthRule(get_replay_redis=_get_replay_redis_for_policy),
            RecentFailureRule(get_replay_redis=_get_replay_redis_for_policy),
            PredictionConfidenceRule(
                threshold=settings.AGENT_PREDICTION_CONFIDENCE_THRESHOLD,
            ),
        ])
        app.state.policy_engine = policy_engine

        def _get_gateway_service_for_policy():
            # Lazily resolve the gateway service at request time so that the
            # policy router can be registered before the gateway block runs.
            # The gateway block monkey-patches get_agent_gateway_service on the
            # module, so importing + calling it here always gets the live instance.
            try:
                import app.agent_gateway.service as _gw
                return _gw.get_agent_gateway_service()
            except Exception:
                return None

        app.include_router(create_policy_router(
            get_engine=lambda: app.state.policy_engine,
            get_gateway_service=_get_gateway_service_for_policy,
            get_decision_redis=lambda: getattr(app.state, "redis_client", None),
        ))
        logger.info("Policy router registered at /policy/*")
    except Exception as exc:
        logger.warning("Policy router not registered: %s", exc)

    # Agent Gateway endpoints (/agent/action/*)
    try:
        from app.agent_gateway.api import create_agent_gateway_router
        from app.agent_gateway.service import AgentGatewayService, RethinkCounter
        import app.agent_gateway.service as _gw_module

        # _recent_failure_check: reads pattern features from the same store that
        # RecentFailureRule uses so tier classification correctly elevates targets
        # with recent failures to full tier (rather than relying on the policy
        # engine to catch them after tier classification).
        async def _recent_failure_check(target: str) -> bool:
            """Return True if the target has recent failures in the pattern store."""
            try:
                from app.patterns.store import get_all_features
                from app.patterns.models import graded_only
                r = getattr(app.state, "replay_redis", None) or app.state.redis_client
                # Rates count graded evidence only (outcome truth, 2026-08-23);
                # mirrors RecentFailureRule in app.policy.rules.
                features = graded_only(await get_all_features(r, limit=20))
                if not features:
                    return False
                target_norm = target.replace("\\", "/")
                failure_count = 0
                total_with_file = 0
                for f in features:
                    file_match = any(
                        target_norm.endswith(fp.replace("\\", "/")) or fp.replace("\\", "/").endswith(target_norm)
                        for fp in f.file_paths
                    )
                    if file_match:
                        total_with_file += 1
                        if f.outcome == "failure":
                            failure_count += 1
                # Threshold: 3+ matching sessions with ≥50% failure rate
                return total_with_file >= 3 and failure_count / total_with_file >= 0.5
            except Exception as exc:
                logger.debug("recent_failure_check error: %s", exc)
                return False

        # Use a shared Redis client for fastpath reads in decide() and writes in record().
        def _get_fastpath_redis():
            r = getattr(app.state, "replay_redis", None)
            if r is not None:
                return r
            return app.state.redis_client

        _fastpath_redis_client = _get_fastpath_redis()

        from app.agent_gateway.fastpath import check_fastpath as _check_fastpath_fn

        async def _fastpath_check(agent_id: str, action_type: str, target: str) -> bool:
            return await _check_fastpath_fn(_fastpath_redis_client, agent_id, action_type, target)

        async def _session_touched_check(session_id: str, target: str) -> bool:
            """Stub: full session-touch tracking is deferred.

            Returns False; meaning we never demote to auto via this signal.
            """
            global _session_touched_check_warned
            if not _session_touched_check_warned:
                logger.info(
                    "session_touched_check is a stub — tier demotion via clean session touch is not yet active"
                )
                _session_touched_check_warned = True
            return False

        # Reuse the module-level _replay_emit already defined in this file.
        # It is best-effort (swallows exceptions) and wraps replay.emitter.emit.

        # Use app.state.replay_redis if available; fall back to main Redis client.
        # RethinkCounter only needs basic .incr/.expire/.delete.
        def _get_rethink_redis():
            r = getattr(app.state, "replay_redis", None)
            if r is not None:
                return r
            return app.state.redis_client

        _rethink_counter = RethinkCounter(_get_rethink_redis())

        # Living Procedures pre-edit stage. Reads app.state.redis_client through
        # a closure rather than capturing it, so a client replaced later in the
        # lifespan is picked up; it holds no vector client at all (I5 — the
        # pre-edit path performs no Qdrant call and no embed).
        from app.procedures.observe import ProcedureObserver

        _procedure_observer = ProcedureObserver(
            get_redis=lambda: getattr(app.state, "redis_client", None),
            settings_fn=get_settings,
        )

        # policy_engine is constructed in the block above and stored on app.state.
        # We reference it via app.state so the gateway always gets the live instance.
        _gateway_service = AgentGatewayService(
            policy_engine=app.state.policy_engine,
            recent_failure_check=_recent_failure_check,
            fastpath_check=_fastpath_check,
            session_touched_check=_session_touched_check,
            replay_emitter=_replay_emit,
            rethink_counter=_rethink_counter,
            prediction_redis=_get_rethink_redis(),  # Redis-backed prediction store (cross-process safe)
            fastpath_redis=_fastpath_redis_client,
            policy_decision_redis=app.state.redis_client,  # audit log of block/rethink decisions
            procedure_observer=_procedure_observer,
        )

        # Override module-level DI hook so router resolves to real service.
        _gw_module.get_agent_gateway_service = lambda: _gateway_service

        app.include_router(
            create_agent_gateway_router(get_service=_gw_module.get_agent_gateway_service)
        )
        logger.info("Agent Gateway router registered with real service")
    except Exception as exc:
        logger.warning("Agent Gateway router not registered: %s", exc)

    # Replay Engine query endpoints (/replay/*)
    try:
        from replay.api import create_replay_router

        def _get_replay_redis():
            return app.state.replay_redis

        app.include_router(create_replay_router(_get_replay_redis))
        logger.info("Replay router registered at /replay/*")
    except Exception as exc:
        logger.warning("Replay router not registered (non-critical): %s", exc)

    # Skill CRUD endpoints (/skills/*, /skill/evaluate)
    try:
        from app.skills.api import create_skills_router
        app.include_router(create_skills_router())
        logger.info("Skills router registered at /skills/*")
    except Exception as exc:
        logger.warning("Skills router not registered: %s", exc)

    # Pre-flight briefing aggregator (/briefing) — SP1b-server
    try:
        from app.briefing.api import create_briefing_router
        app.include_router(create_briefing_router())
        logger.info("Briefing router registered at /briefing")
    except Exception as exc:
        logger.warning("Briefing router not registered (non-critical): %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    app.state.graph_client = Neo4jClient(settings)
    app.state.vector_client = VectorClient(settings)
    app.state.redis_client = redis.asyncio.from_url(settings.REDIS_URL)
    app.state.http_client = httpx.AsyncClient(timeout=15.0)
    app.state.start_time = datetime.now(timezone.utc)

    await app.state.graph_client.connect()
    await app.state.graph_client.ensure_indexes()
    await app.state.vector_client.initialize()

    # Replay Redis client (DB 6) — separate from main Cortex Redis (DB 0)
    try:
        from replay.config import get_replay_settings
        replay_settings = get_replay_settings()
        app.state.replay_redis = redis.asyncio.from_url(
            replay_settings.REDIS_URL, decode_responses=True,
        )
        logger.info("Replay Redis connected (DB 6)")
    except Exception as exc:
        app.state.replay_redis = None
        logger.warning("Replay Redis not available (non-critical): %s", exc)

    # Auth system initialization (async).
    # Reliability Principle (SP1a §2): when AUTH_ENABLED=true an init failure
    # is FATAL-LOUD — silently falling back to pass-through would leave the
    # API open while the operator believes auth is on. No try/except here.
    from auth.config import get_auth_settings
    from auth.middleware import init_auth

    auth_settings = get_auth_settings()
    app.state.auth_redis = redis.asyncio.from_url(
        auth_settings.REDIS_URL, decode_responses=True,
    )
    await init_auth(
        redis_client=app.state.auth_redis,
        enabled=auth_settings.ENABLED,
    )
    logger.info("Auth initialized (enabled=%s)", auth_settings.ENABLED)

    # Migration order is load-bearing: workspace/owner -> credentials ->
    # memories -> verified counts -> only then serve filtered reads.
    from app.workspace_migration import migrate_single_workspace

    app.state.workspace = await migrate_single_workspace(
        app.state.auth_redis, app.state.vector_client
    )
    app.state.rag_engine = RAGEngine(
        graph=app.state.graph_client,
        vector=app.state.vector_client,
        settings=settings,
        http_client=app.state.http_client,
    )

    # Vault initialization (shares Redis DB 7 with auth)
    app.state.vault_redis = None
    try:
        from vault.config import get_vault_settings
        from vault.store import init_vault

        vault_settings = get_vault_settings()
        if vault_settings.ENABLED and vault_settings.KEY:
            if app.state.auth_redis is not None:
                app.state.vault_redis = app.state.auth_redis
            else:
                app.state.vault_redis = redis.asyncio.from_url(
                    vault_settings.REDIS_URL, decode_responses=True,
                )
            init_vault(app.state.vault_redis, vault_settings.KEY)
            logger.info("Vault initialized (encrypted storage on Redis DB 7)")
            from vault import raw_reads
            if not await raw_reads.decide_once(app.state.vault_redis):
                logger.warning("Agents can still read vault secrets that are not set up. Close this in the "
                               "dashboard's Vault tab.")
        else:
            logger.info("Vault disabled or VAULT_KEY not set")
    except Exception as exc:
        logger.warning("Vault init failed (non-critical): %s", exc)

    # Initialize corpus module (Qdrant chunks + Redis source tracking)
    settings = get_settings()
    if settings.CORPUS_ENABLED:
        try:
            from corpus.pipeline import ingest_document as _ingest_doc
            from corpus.store import list_sources as _list_sources
            from corpus.store import delete_source as _delete_source
            import corpus.api as corpus_api

            _vector = app.state.vector_client
            _redis = app.state.redis_client

            async def _do_ingest(
                content, source_name, source_type,
                workspace_id=None, member_id=None,
                visibility="workspace", metadata=None,
            ):
                return await _ingest_doc(
                    content=content,
                    source_name=source_name,
                    source_type=source_type,
                    vector_client=_vector,
                    redis_client=_redis,
                    workspace_id=workspace_id,
                    member_id=member_id,
                    visibility=visibility,
                    metadata=metadata,
                )

            async def _do_sources():
                return await _list_sources(
                    redis_client=_redis,
                )

            async def _do_delete(source_name):
                return await _delete_source(
                    source_name=source_name,
                    vector_client=_vector,
                    redis_client=_redis,
                )

            corpus_api.ingest_document = _do_ingest
            corpus_api.get_corpus_sources = _do_sources
            corpus_api.delete_corpus_source = _do_delete
            # identity-v2 D6: corpus/ takes no dependency on app.config (it is
            # a shared module used outside Cortex), so the MIGRATION_FREEZE
            # gate is threaded through the same module-level-callable
            # mechanism as the three hooks above, rather than app.migration_gate's
            # FastAPI dependency.
            corpus_api.is_migration_frozen = lambda: get_settings().MIGRATION_FREEZE

            logger.info("Corpus module initialized (Qdrant chunks + Redis source tracking)")
        except Exception as exc:
            logger.warning("Corpus init failed (non-critical): %s", exc)

    _register_feature_routers(app)

    yield

    # Cleanup
    if getattr(app.state, "replay_redis", None):
        await app.state.replay_redis.aclose()
    if getattr(app.state, "auth_redis", None):
        await app.state.auth_redis.aclose()
    vault_redis = getattr(app.state, "vault_redis", None)
    if vault_redis is not None and vault_redis is not getattr(app.state, "auth_redis", None):
        await vault_redis.aclose()

    await app.state.http_client.aclose()
    await app.state.vector_client.close()
    await app.state.graph_client.close()
    await app.state.redis_client.aclose()


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="FirekeepCortex",
    description="Memory-as-a-Service for LLM agents",
    version=VERSION,
    lifespan=lifespan,
)

app.state.limiter = limiter


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


class _BodyTooLargeError(Exception):
    """Internal sentinel raised when chunked request body exceeds the limit."""


class RequestBodySizeLimitMiddleware:
    """Reject requests exceeding MAX_REQUEST_BODY_BYTES.

    Checks Content-Length header upfront and also tracks actual bytes
    received to guard against chunked-encoding bypass.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_REQUEST_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The vault's exchange streams uploads to other services and counts them against its own,
        # larger limit (VAULT_OUT_MAX_BODY_BYTES, vault/exchange.py).
        if scope["type"] == "http" and not scope.get("path", "").startswith("/out/"):
            headers = dict(scope.get("headers", []))
            content_length = headers.get(b"content-length")
            if content_length is not None and int(content_length) > self.max_bytes:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request body too large"},
                )
                await response(scope, receive, send)
                return

            # Track actual bytes for chunked/streaming requests
            total_bytes = 0
            max_bytes = self.max_bytes

            async def receive_with_limit() -> dict:
                nonlocal total_bytes
                message = await receive()
                if message.get("type") == "http.request":
                    body = message.get("body", b"")
                    total_bytes += len(body)
                    if total_bytes > max_bytes:
                        raise _BodyTooLargeError()
                return message

            try:
                await self.app(scope, receive_with_limit, send)
            except _BodyTooLargeError:
                try:
                    response = JSONResponse(
                        status_code=413,
                        content={"detail": "Request body too large"},
                    )
                    await response(scope, receive, send)
                except Exception:
                    pass
            return
        await self.app(scope, receive, send)


class RequestIDMiddleware:
    """Inject a unique X-Request-Id into each request and response.

    If the client provides an X-Request-Id header, it is preserved.
    Otherwise, a new UUID is generated.
    The ID is stored in request scope for use by exception handlers.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        existing_id = headers.get(b"x-request-id", b"").decode("utf-8", errors="replace")
        # Sanitize client-supplied request IDs: allow only safe chars, max 128 chars
        if existing_id and len(existing_id) <= 128 and all(
            c.isalnum() or c in "-_." for c in existing_id
        ):
            request_id = existing_id
        else:
            request_id = str(uuid.uuid4())

        # Store in scope for downstream access
        scope.setdefault("state", {})
        scope["state"]["request_id"] = request_id

        async def send_with_request_id(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode("utf-8")))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_request_id)


def _get_request_id(request: Request) -> str | None:
    """Extract request ID from request state, with fallback."""
    try:
        return request.state.request_id
    except AttributeError:
        return None


# Middleware runs OUTERMOST-first, but add_middleware() PREPENDS — so the LAST
# middleware registered below is the OUTERMOST at runtime. This block is
# therefore written in REVERSE of execution order.
#
# CORS MUST be outermost: a cross-origin preflight is an OPTIONS request that
# browsers send WITHOUT the X-API-Key header. If auth wrapped CORS, that
# preflight would be 401'd before CORS could answer it — blocking every
# cross-origin browser client even when it holds a valid key. With CORS
# outermost, the preflight short-circuits at CORS; real (non-OPTIONS) requests
# still fall through to the auth gate, and auth's own 401/503 responses get
# CORS headers attached on the way out.
#
# Execution order (outer -> inner): CORS -> RequestID -> FirekeepKeyAuth -> RequestBodySize -> App
from auth.asgi import FirekeepKeyAuthMiddleware
from auth.config import get_auth_settings as _get_auth_settings

app.add_middleware(RequestBodySizeLimitMiddleware)

# Auth skip list, split into prefix vs. exact matches (auth/asgi.py:
# skip_paths does path.startswith(prefix); skip_exact_paths matches the
# literal path only). Every entry here is a route reachable with no key, so
# keep both lists as short as possible (docs/THREAT-MODEL.md §5.1).
#
# "/dashboard" and "/dashboard/" are deliberately ABSENT. They were exact
# skips for cortex's own legacy HTML dashboard (app/static/dashboard.html),
# which was removed 2026-10-01 together with those two entries
# (THREAT-MODEL §5.2). Before that, "/dashboard" was once a PREFIX skip,
# which exempted GET /dashboard/api/memories and returned real memory content
# to unauthenticated callers (2026-07-26). Everything under /dashboard/api/*
# is auth-gated like any other REST route; the unified dashboard (dashboard/
# index.html, port 8040) reaches it with X-API-Key: DASHBOARD_API_KEY, which
# nginx injects on every /api/cortex/* proxy call
# (dashboard/nginx.conf.template). Do not re-add a /dashboard entry: there
# is no keyless page left to serve. Guarded by
# tests/test_legacy_dashboard_removed.py.
AUTH_SKIP_PREFIXES: tuple[str, ...] = (
    "/health", "/version", "/docs", "/redoc", "/openapi.json",
)
AUTH_SKIP_EXACT_PATHS: tuple[str, ...] = (
    "/enroll",
    "/enroll/anchor",
    "/members/invites/accept",
    "/members/invites/anchor",
)

_auth_settings = _get_auth_settings()
app.add_middleware(
    FirekeepKeyAuthMiddleware,
    enabled=_auth_settings.ENABLED,
    redis_url=_auth_settings.REDIS_URL,
    skip_paths=AUTH_SKIP_PREFIXES,
    skip_exact_paths=AUTH_SKIP_EXACT_PATHS,
)
app.add_middleware(RequestIDMiddleware)

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "PATCH"],
    allow_headers=["Content-Type", "X-API-Key", "X-Request-Id"],
)


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


async def get_graph(request: Request) -> Neo4jClient:
    return request.app.state.graph_client


async def get_vector(request: Request) -> VectorClient:
    return request.app.state.vector_client


async def get_redis(request: Request) -> redis.asyncio.Redis:
    return request.app.state.redis_client


async def get_rag_engine(request: Request) -> RAGEngine:
    return request.app.state.rag_engine


# Revert one credential's writes since T (admin; THREAT-MODEL §5.19).
from app.memory_revert import create_memory_revert_router  # noqa: E402

app.include_router(create_memory_revert_router(get_vector=get_vector, get_redis=get_redis))


# ---------------------------------------------------------------------------
# Exception Handlers
# ---------------------------------------------------------------------------


@app.exception_handler(RateLimitExceeded)
async def handle_rate_limit(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    error = ErrorDetail(
        error_code="RATE_LIMITED",
        detail="Rate limit exceeded. Please slow down.",
        request_id=_get_request_id(request),
        suggestion="Reduce request frequency or contact the administrator.",
    )
    return JSONResponse(status_code=429, content=error.model_dump(exclude_none=True))


@app.exception_handler(GraphConnectionError)
async def handle_graph_error(request: Request, exc: GraphConnectionError) -> JSONResponse:
    logger.error("Graph connection error: %s", exc)
    error = ErrorDetail(
        error_code="GRAPH_UNAVAILABLE",
        detail="Knowledge graph service unavailable",
        request_id=_get_request_id(request),
    )
    return JSONResponse(status_code=503, content=error.model_dump(exclude_none=True))


@app.exception_handler(VectorStoreError)
async def handle_vector_error(request: Request, exc: VectorStoreError) -> JSONResponse:
    logger.error("Vector store error: %s", exc)
    error = ErrorDetail(
        error_code="VECTOR_ERROR",
        detail="Vector store service error",
        request_id=_get_request_id(request),
    )
    return JSONResponse(status_code=502, content=error.model_dump(exclude_none=True))


@app.exception_handler(LLMExtractionError)
async def handle_llm_error(request: Request, exc: LLMExtractionError) -> JSONResponse:
    logger.error("LLM extraction error: %s", exc)
    error = ErrorDetail(
        error_code="LLM_ERROR",
        detail="LLM extraction service error",
        request_id=_get_request_id(request),
    )
    return JSONResponse(status_code=502, content=error.model_dump(exclude_none=True))


@app.exception_handler(StreamIngestionError)
async def handle_stream_error(request: Request, exc: StreamIngestionError) -> JSONResponse:
    logger.error("Stream ingestion error: %s", exc)
    error = ErrorDetail(
        error_code="STREAM_ERROR",
        detail="Event stream ingestion error",
        request_id=_get_request_id(request),
    )
    return JSONResponse(status_code=502, content=error.model_dump(exclude_none=True))


@app.exception_handler(FirekeepCortexError)
async def handle_firekeep_error(request: Request, exc: FirekeepCortexError) -> JSONResponse:
    logger.error("FirekeepCortex error: %s", exc)
    error = ErrorDetail(
        error_code="INTERNAL_ERROR",
        detail="Internal service error",
        request_id=_get_request_id(request),
    )
    return JSONResponse(status_code=500, content=error.model_dump(exclude_none=True))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/version")
async def version() -> dict[str, str]:
    """Return build provenance (version, git SHA, build time).

    Unauthenticated and probes no backends — a cheap liveness + provenance check
    that answers "what code is actually running here?" without introspection.
    """
    return get_version_info()


@app.get("/health", response_model=HealthResponse)
async def health(
    graph: Annotated[Neo4jClient, Depends(get_graph)],
    vector: Annotated[VectorClient, Depends(get_vector)],
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
) -> HealthResponse:
    """Return service health status by probing each backend (cached for 10s)."""
    global _health_cache, _health_cache_time

    now = datetime.now(timezone.utc)
    if (
        _health_cache is not None
        and _health_cache_time is not None
        and (now - _health_cache_time).total_seconds() < _HEALTH_CACHE_TTL_SECONDS
    ):
        return _health_cache

    async with _health_lock:
        # Re-check after acquiring lock to avoid redundant probes
        now = datetime.now(timezone.utc)
        if (
            _health_cache is not None
            and _health_cache_time is not None
            and (now - _health_cache_time).total_seconds() < _HEALTH_CACHE_TTL_SECONDS
        ):
            return _health_cache

        services: dict[str, ServiceStatus] = {}

        # Redis
        try:
            await redis_client.ping()
            services["redis"] = ServiceStatus(status="connected")
        except Exception as exc:
            logger.warning("Redis health check failed: %s", exc)
            services["redis"] = ServiceStatus(status="disconnected", detail="Service unreachable")

        # Neo4j
        try:
            await graph.ping()
            services["graph"] = ServiceStatus(status="connected")
        except Exception as exc:
            logger.warning("Neo4j health check failed: %s", exc)
            services["graph"] = ServiceStatus(status="disconnected", detail="Service unreachable")

        # Qdrant
        try:
            await vector.ping()
            services["qdrant"] = ServiceStatus(status="connected")
        except Exception as exc:
            logger.warning("Qdrant health check failed: %s", exc)
            services["qdrant"] = ServiceStatus(status="disconnected", detail="Service unreachable")

        # Embeddings. NOT folded into the `qdrant` row: Qdrant being reachable
        # and the embedding model being loadable are independent facts, and
        # merging them is how "the stack is up" came to imply "your memories are
        # searchable" when the ~3.3GB model pull now finishes in the background.
        #
        # Reported as "warming" rather than "disconnected" so it does NOT drag
        # the overall status to degraded on a first install. This is a real
        # transient state on the documented happy path, and a red health page
        # five minutes after a successful install teaches people to ignore the
        # health page.
        try:
            embeddings_ok, embeddings_detail = await vector.embeddings_ready()
            services["embeddings"] = ServiceStatus(
                status="connected" if embeddings_ok else "warming",
                detail=embeddings_detail,
            )
        except Exception as exc:  # noqa: BLE001 — defence in depth; the probe already swallows
            logger.warning("Embedding health check failed: %s", exc)
            services["embeddings"] = ServiceStatus(status="warming", detail="probe failed")

        # Uptime
        uptime_seconds: float | None = None
        try:
            start_time = app.state.start_time
            uptime_seconds = (now - start_time).total_seconds()
        except AttributeError:
            pass

        # Memory count from Qdrant
        memory_count = await vector.memory_count()

        # "warming" is deliberately NOT degraded. It is a transient state on the
        # documented happy path (the model pull finishes in the background since
        # install.sh stopped blocking on it), it resolves without intervention,
        # and a health page that goes red minutes after a successful install is
        # a health page people learn to ignore. The `embeddings` row still says
        # exactly what is true, and `firekeep doctor` surfaces it as a WARN with
        # the honest consequence — writes are stored and queued, not searchable.
        all_connected = all(
            s.status in ("connected", "warming") for s in services.values()
        )
        result = HealthResponse(
            status="ok" if all_connected else "degraded",
            services=services,
            version=VERSION,
            uptime_seconds=uptime_seconds,
            memory_count=memory_count,
        )

        # Replay stream monitoring
        try:
            if getattr(app.state, "replay_redis", None):
                stream_len = await app.state.replay_redis.xlen("rp:events")
                from replay.config import get_replay_settings
                rp_settings = get_replay_settings()
                result.replay_stream_length = stream_len
                result.replay_stream_utilization = round(stream_len / rp_settings.STREAM_MAXLEN, 4)
        except Exception:
            pass

        # Replay emitter backpressure metrics
        try:
            from replay.emitter import get_emitter_stats
            result.replay_emitter = get_emitter_stats()
        except Exception:
            pass

        # Backfill queue depths (SP0 A2) — memories awaiting vector backfill.
        # DLQ > 0 means memories are permanently vector-less until reprocessed.
        try:
            from app.workers.backfill import BACKFILL_DLQ_KEY, BACKFILL_STREAM_KEY

            result.backfill_queue_depth = int(await redis_client.xlen(BACKFILL_STREAM_KEY))
            result.backfill_dlq_depth = int(await redis_client.llen(BACKFILL_DLQ_KEY))
        except Exception as exc:
            logger.warning("Backfill depth probe failed: %s", exc)

        _health_cache = result
        _health_cache_time = now
        return result


def _member_labels(request: Request):
    """Teammate display names for recall's trust tiers (THREAT-MODEL §5.20)."""
    from app.engine.provenance import redis_member_labels
    from auth import keys as _auth_keys

    return redis_member_labels(
        getattr(request.app.state, "auth_redis", None) or _auth_keys._redis
    )


@app.post("/memory/recall", response_model=RecallResponse, dependencies=[_MEMORY_READ])
@limiter.limit(lambda: get_settings().RATE_LIMIT)
async def memory_recall(
    request: Request,
    query: ContextQuery,
    engine: Annotated[RAGEngine, Depends(get_rag_engine)],
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
) -> RecallResponse:
    """Dual-retrieval memory recall: graph + vector search, merged and scored."""
    from auth.principal import request_principal

    query.project = canonical_project(query.project, get_settings().PROJECT_ALIASES)
    principal = request_principal(request)
    result = await engine.recall(
        query,
        workspace_id=principal["workspace_id"],
        member_id=principal["member_id"],
        viewer=principal,
        member_labels=_member_labels(request),
    )
    result.request_id = _get_request_id(request)
    result.namespace = query.namespace

    # SP0 B2: access-count accumulator. Best-effort HINCRBY into a Redis hash
    # (no Qdrant write-on-read on the hot path); the memory-agent periodic
    # pass flushes deltas into Qdrant payloads and GC merges both.
    accessed_ids: list[str] = []
    try:
        accessed_ids = result.memory_ids
        if accessed_ids:
            now_iso = datetime.now(timezone.utc).isoformat()
            pipe = redis_client.pipeline()
            for mem_id in accessed_ids:
                pipe.hincrby("memory:access_counts", mem_id, 1)
                # last-recall timestamp — feeds the skill staleness sweep; also
                # covers skills surfaced through general RAG (the high-volume
                # signal), not just skill_recall.
                pipe.hset("memory:last_recalled", mem_id, now_iso)
            await pipe.execute()
    except Exception as exc:
        logger.warning("Failed to record access counts: %s", exc)

    # Replay: trace memory read
    sid = request.headers.get("X-Session-Id", "unknown")
    aid = request.headers.get("X-Agent-Id", "unknown")
    await _bump_untagged_counter(redis_client, sid)
    store_counts = _store_counts(s.store for s in result.sources)
    await _bump_recall_store_mix(
        redis_client, store_counts,
        budget_bound=result.tokens_used >= query.token_budget,
    )
    await _replay_emit(
        "memory_read",
        session_id=sid,
        agent_id=aid,
        workspace_id=principal["workspace_id"],
        member_id=principal["member_id"],
        payload={
            "query": query.task[:200],
            "top_k": query.top_k,
            # None for deliberate calls; "prompt-hook" for pushed recall.
            "trigger": query.trigger,
            "result_count": len(result.sources),
            # Which leg produced each RETURNED row — see _store_counts.
            "store_counts": store_counts,
            # Whether the token budget, not top_k, decided how much came back.
            "tokens_used": result.tokens_used,
            "token_budget": query.token_budget,
            # `top_score` is RecallResponse.score, which is max() over scores
            # that have been through _min_max_normalize -- so it is exactly 1.0
            # whenever any result survives, by construction. Measured live
            # 2026-08-06: "how do I deploy to the VPS", "what is the qdrant
            # collection name" and "zzz nonsense query about knitting patterns"
            # ALL returned 1.0. Kept for payload compatibility, but it is a
            # constant, not a relevance signal.
            "top_score": result.score,
            # The number that actually varies: best PRE-normalization relevance
            # (cosine for vector entries, the jaccard/distance blend for graph
            # ones). Same reasoning as the confidence band in
            # engine/rag.py::_format_markdown -- "a band that cannot come out
            # low is not a band" -- applied to the metric that reads this.
            "raw_top_score": _raw_top_score(result.sources),
            "namespace": query.namespace,
            # OWM: the ids RETURNED, so a nightly pass can join which sessions
            # saw which memories to how those sessions ended (app/owm.py).
            "memory_ids": accessed_ids[:50],
        },
    )

    # Fire webhooks (best-effort)
    try:
        redis_client = request.app.state.redis_client
        asyncio.create_task(fire_webhooks(
            redis_client, "memory.recalled",
            {"query": query.task[:200], "result_count": len(result.sources),
             "top_score": result.score},
            query.namespace,
        ))
    except Exception:
        pass

    return result


# Provenance fields every memory write records beside workspace_id/member_id
# (2026-10-04). Nested under the point's `metadata` (vector.upsert promotes
# only _PROMOTED_PAYLOAD_KEYS), so corpus/skill payloads are untouched.
_PROVENANCE_KEYS = (
    "credential_id", "runtime_id", "runtime_label", "delegated_by_credential_id",
)


async def _store_memory_learning(
    request: Request,
    log: ActionLog,
    graph: Neo4jClient,
    vector: VectorClient,
    redis_client: redis.asyncio.Redis,
    attribution: dict[str, Any],
    *,
    writer: dict[str, Any],
) -> LearnResponse:
    """Store an action log in both stores, attributed to ``attribution``.

    ``attribution`` is already verified (auth/principal.py
    request_attribution or delegated_attribution): workspace, member and
    credential come from the auth layer, ``runtime_label`` is the client's
    display label and decides nothing. One body for both /memory/learn routes,
    so a delegated write gets the same secret scan, point id, backfill,
    contradiction pass and replay trace as a direct one.
    """
    log.project = canonical_project(log.project, get_settings().PROJECT_ALIASES)

    # Per-credential write ceiling (THREAT-MODEL §5.19), charged to ``writer``
    # -- the verified key that ARRIVED (the route's scope dependency). On the
    # delegated route that is the service key, which is exempt. Before
    # anything is written.
    from app.write_limit import charge_memory_write

    await charge_memory_write(
        writer, redis_client, surface="memory_learn", namespace=log.namespace,
    )

    # Secret detection
    try:
        from app.secret_scan import scan_action_log
        settings = get_settings()
        scan_enabled = getattr(settings, "SECRET_SCAN_ENABLED", True)
        scan_mode = getattr(settings, "SECRET_SCAN_MODE", "warn")
        if scan_enabled:
            findings = scan_action_log(log.action, log.outcome, log.resolution)
            if findings:
                finding_types = [f["type"] for f in findings]
                if scan_mode == "block":
                    raise HTTPException(
                        status_code=422,
                        detail=f"Secret detected in memory content: {', '.join(finding_types)}. "
                               "Remove secrets before storing to memory.",
                    )
                else:
                    logger.warning(
                        "Secret scan warning: %d potential secret(s) in learn request: %s",
                        len(findings), finding_types,
                    )
    except HTTPException:
        raise
    except Exception as e:
        logger.debug("Secret scan failed (non-blocking): %s", e)

    text = f"{log.action}. The outcome was: {log.outcome}."
    if log.resolution:
        text += f" Resolution: {log.resolution}"

    # agent_id stays the client's runtime label -- a DISPLAY field. Who wrote
    # the memory is attribution's workspace/member/credential.
    sid = attribution["session_id"]
    aid = attribution["runtime_label"]
    principal = attribution
    provenance = {key: attribution.get(key) for key in _PROVENANCE_KEYS}

    # The Qdrant point id is derived from the text, so it is knowable BEFORE the
    # write and can be handed to the graph in the same gather. Without it the
    # Neo4j row carries no back-link and recall cannot verify its lifecycle
    # against the authoritative vector record.
    #
    # identity-v2 D2: minted ONCE via memory_point_id and passed to BOTH the
    # graph write and vector.upsert's point_id= — previously each store
    # re-derived its own id (the graph via a bare uuid5(text), the vector
    # store via its own internal mint), a parallel-computation coincidence
    # that only matched by accident and diverges the moment either side's
    # scoping changes.
    from app.db.vector import memory_point_id

    memory_id = memory_point_id(principal["workspace_id"], log.namespace, text)

    graph_result, vector_result = await asyncio.gather(
        graph.merge_action_log(
            log,
            namespace=log.namespace,
            memory_id=memory_id,
            workspace_id=principal["workspace_id"],
            member_id=principal["member_id"],
        ),
        vector.upsert(
            text=text,
            metadata={
                "source": "action_log",
                "tags": log.tags,
                "domain": log.domain,
                "memory_type": log.memory_type,
                "agent_id": aid,
                "session_id": sid,
                "project": log.project,
                "workspace_id": principal["workspace_id"],
                "member_id": principal["member_id"],
                **provenance,
                **({"occurred_at": log.occurred_at.isoformat()} if log.occurred_at else {}),
            },
            namespace=log.namespace,
            point_id=memory_id,
        ),
        return_exceptions=True,
    )

    graph_failed = isinstance(graph_result, BaseException)
    vector_failed = isinstance(vector_result, BaseException)

    if graph_failed and vector_failed:
        logger.error("Both stores failed: graph=%s, vector=%s", graph_result, vector_result)
        raise GraphConnectionError(f"Both stores failed during learn: {graph_result}")

    if graph_failed:
        logger.error("Graph write failed (vector succeeded): %s", graph_result)
        return LearnResponse(
            status="partial",
            graph_id=None,
            vector_id=str(vector_result),
            namespace=log.namespace,
        )

    if vector_failed:
        logger.error("Vector write failed (graph succeeded): %s", vector_result)
        # SP0 A2: never leave a memory silently vector-less — enqueue for
        # background backfill (Redis stream, drained by Celery beat).
        backfill_queued = False
        try:
            from app.workers.backfill import enqueue_backfill

            # Reuse the SAME id computed once above — never re-derive it here.
            await enqueue_backfill(
                memory_id=memory_id,
                text=text,
                payload={
                    "source": "action_log",
                    "tags": log.tags,
                    "domain": log.domain,
                    "memory_type": log.memory_type,
                    "agent_id": aid,
                    "session_id": sid,
                    "project": log.project,
                    "workspace_id": principal["workspace_id"],
                    "member_id": principal["member_id"],
                    **provenance,
                    **({"occurred_at": log.occurred_at.isoformat()} if log.occurred_at else {}),
                    "namespace": log.namespace,
                },
                redis_client=redis_client,
            )
            backfill_queued = True
        except Exception as enqueue_exc:
            logger.error(
                "Backfill enqueue FAILED — memory is vector-less with NO retry "
                "queued (action=%.80s): %s",
                log.action,
                enqueue_exc,
            )
        return LearnResponse(
            status="partial",
            graph_id=str(graph_result),
            vector_id=None,
            namespace=log.namespace,
            backfill_queued=backfill_queued,
        )

    # Contradiction detection — auto-supersede similar old memories
    superseded: list[str] = []
    try:
        superseded = await detect_and_supersede(
            vector=vector,
            graph=graph,
            new_text=text,
            new_vector_id=str(vector_result),
            new_graph_id=str(graph_result),
            domain=log.domain,
            namespace=log.namespace,
            workspace_id=principal["workspace_id"],
        )
    except Exception:
        logger.warning("Contradiction detection failed, continuing")

    # Fire webhooks in background (best-effort)
    try:
        asyncio.create_task(fire_webhooks(
            redis_client, "memory.learned",
            {"graph_id": graph_result, "vector_id": vector_result, "action": log.action,
             "superseded": superseded},
            namespace=log.namespace,
        ))
    except Exception as e:
        logger.warning("Webhook fire failed: %s", e)

    learn_response = LearnResponse(
        status="stored",
        graph_id=graph_result,
        vector_id=vector_result,
        namespace=log.namespace,
        superseded=superseded,
    )

    # Replay: trace memory write (sid/aid extracted earlier for upsert payload)
    await _bump_untagged_counter(redis_client, sid)
    await _replay_emit(
        "memory_write",
        session_id=sid,
        agent_id=aid,
        workspace_id=principal["workspace_id"],
        member_id=principal["member_id"],
        payload={
            "action_summary": log.action[:200],
            "memory_type": log.memory_type,
            "memory_id": graph_result or "",
            "vector_id": str(vector_result) if vector_result else "",
            "namespace": log.namespace,
            "superseded_count": len(superseded),
            **provenance,
        },
        outcome="success",
    )

    return learn_response


@app.post("/memory/learn", response_model=LearnResponse,
          dependencies=[_MEMORY_WRITE, Depends(require_not_frozen)])
@limiter.limit(lambda: get_settings().RATE_LIMIT)
async def memory_learn(
    request: Request,
    log: ActionLog,
    graph: Annotated[Neo4jClient, Depends(get_graph)],
    vector: Annotated[VectorClient, Depends(get_vector)],
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
    # The route's gate, named so the verified key reaches the write ceiling.
    identity: Annotated[dict, _MEMORY_WRITE],
) -> LearnResponse:
    """Store knowledge attributed to the caller's verified credential."""
    if has_delegated_attribution_headers(request):
        # Refused, not ignored: silently dropping the header would store the
        # write as the CALLER while the caller believes it delegated.
        raise HTTPException(
            status_code=400,
            detail="Delegated attribution is accepted only at /memory/learn/delegated",
        )
    return await _store_memory_learning(
        request, log, graph, vector, redis_client, request_attribution(request),
        writer=identity,
    )


@app.post("/memory/learn/delegated", response_model=LearnResponse,
          dependencies=[Depends(require_not_frozen)])
@limiter.limit(lambda: get_settings().RATE_LIMIT)
async def memory_learn_delegated(
    request: Request,
    log: ActionLog,
    graph: Annotated[Neo4jClient, Depends(get_graph)],
    vector: Annotated[VectorClient, Depends(get_vector)],
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
    identity: Annotated[dict, Depends(require_scope(DELEGATED_WRITE_SCOPE))],
) -> LearnResponse:
    """Store knowledge FOR the member a service names (2026-10-04).

    For asynchronous Firekeep services -- Bridge's distiller writes a session's
    distillate after the member's request is long gone, and its own key is
    minted as the deployment owner. The service key authorizes the write
    (``memory:write:delegated``, service-only, matched literally -- a ``*``
    key does not pass); the member and credential recorded as provenance are
    verified against the auth store (auth/principal.py delegated_attribution).
    """
    from auth import keys as _keys

    auth_redis = getattr(request.app.state, "auth_redis", None) or _keys._redis
    try:
        attribution = await delegated_attribution(
            request, identity, redis_client=auth_redis,
        )
    except DelegatedAttributionError as exc:
        # One answer for every failure: the route must not tell a caller which
        # members or credentials exist.
        logger.warning("Delegated memory write refused: %s", exc)
        raise HTTPException(
            status_code=403, detail="Delegated attribution could not be verified",
        ) from exc
    return await _store_memory_learning(
        request, log, graph, vector, redis_client, attribution, writer=identity,
    )


@app.post("/memory/stream", response_model=StreamResponse,
          dependencies=[_MEMORY_WRITE, Depends(require_not_frozen)])
@limiter.limit(lambda: get_settings().RATE_LIMIT)
async def memory_stream(
    request: Request,
    events: GenericEventIngest | list[GenericEventIngest],
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
    identity: Annotated[dict, _MEMORY_WRITE],
) -> StreamResponse:
    """Push event(s) onto the Redis ingestion queue for background processing."""
    settings = get_settings()

    if isinstance(events, GenericEventIngest):
        events = [events]

    if len(events) > MAX_BATCH_SIZE:
        raise HTTPException(
            status_code=422,
            detail=f"Batch size exceeds maximum of {MAX_BATCH_SIZE}",
        )

    # One unit per event: the sleep cycle later writes graph nodes with no
    # identity, so intake is the only point a credential can be charged.
    from app.write_limit import charge_memory_write

    await charge_memory_write(
        identity, redis_client, surface="memory_stream",
        units=len(events), namespace=events[0].namespace if events else "default",
    )

    try:
        pipe = redis_client.pipeline()
        for event in events:
            pipe.lpush(settings.REDIS_STREAM_KEY, event.model_dump_json())
        await pipe.execute()
    except Exception as exc:
        raise StreamIngestionError(f"Failed to push events to Redis: {exc}") from exc

    # Fire webhooks in background (best-effort)
    try:
        asyncio.create_task(fire_webhooks(
            redis_client, "stream.ingested",
            {"count": len(events), "source": events[0].source},
            namespace=events[0].namespace if events else "default",
        ))
    except Exception as e:
        logger.warning("Webhook fire failed: %s", e)

    return StreamResponse(status="queued", queued=len(events))


@app.post("/memory/feedback", response_model=FeedbackResponse,
          dependencies=[_MEMORY_WRITE, Depends(require_not_frozen)])
@limiter.limit(lambda: get_settings().RATE_LIMIT)
async def memory_feedback(
    request: Request,
    feedback: FeedbackRequest,
    vector: Annotated[VectorClient, Depends(get_vector)],
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
    # The same dependency as the route's gate (FastAPI runs it once per
    # request), named here so the verified principal is in hand.
    identity: Annotated[dict, _MEMORY_WRITE],
) -> FeedbackResponse:
    """Record relevance feedback for recalled memories.

    Updates the Qdrant payload metadata for each referenced memory point
    with the feedback signal (useful/not useful) and optional comment.

    Only points the caller could recall are voted on (its workspace; another
    member's member-private point only for an operator), and a verified
    credential's repeat vote replaces its earlier one -- see
    VectorClient.set_feedback. An out-of-scope id counts as not updated.
    """
    from auth import keys as _auth_keys

    authenticated = bool(identity.get("authenticated"))
    operator = not authenticated or _auth_keys.scopes_allow(
        identity.get("scopes", []), "admin")
    updated = 0
    timestamp = datetime.now(timezone.utc).isoformat()
    for memory_id in feedback.memory_ids:
        try:
            await vector.set_feedback(
                memory_id=memory_id,
                useful=feedback.useful,
                comment=feedback.comment,
                timestamp=timestamp,
                # "" (never None) so a principal missing its workspace matches
                # nothing rather than skipping the check.
                workspace_id=identity.get("workspace_id") or "",
                member_id=identity.get("member_id"),
                see_private=operator,
                # The CREDENTIAL, not the member: dashboard-minted and
                # firekeep-admin keys all carry the owner's member_id, so a
                # member ballot would merge distinct people into one vote.
                voter=identity.get("credential_id") if authenticated else None,
            )
            updated += 1
        except Exception:
            logger.warning("Failed to update feedback for memory %s", memory_id)

    # Replay: trace the APPLIED stage of memory_read -> memory_feedback ->
    # session grade. feedback.memory_ids are the same Qdrant point ids that
    # memory_read stamps as memory_ids, so they're emitted as-is.
    sid = request.headers.get("X-Session-Id", "unknown")
    aid = request.headers.get("X-Agent-Id", "unknown")
    await _bump_untagged_counter(redis_client, sid)
    from auth.principal import request_principal

    principal = request_principal(request)
    await _replay_emit(
        "memory_feedback",
        session_id=sid,
        agent_id=aid,
        # The verified writer — replay reads are scoped per event (replay/authz.py).
        workspace_id=principal["workspace_id"],
        member_id=principal["member_id"],
        payload={
            "memory_ids": feedback.memory_ids[:50],
            "useful": feedback.useful,
            # Bool only -- the comment body itself must never leave this payload.
            "comment_present": feedback.comment is not None,
            "updated": updated,
        },
    )

    return FeedbackResponse(status="recorded", updated=updated)


_REQUIRE_ADMIN = require_any_scope("admin")


async def _operator_when_enforced(request: Request) -> None:
    """Admin when auth is enforced; the anonymous owner when it is not.

    NOT require_scope("admin"): with auth off no caller can hold admin
    (auth/keys.py ANONYMOUS_SCOPES), and the dashboard's discipline card calls
    this on personal boxes too. Same split as skills/api.py
    `_has_review_authority`.
    """
    from auth import keys as _auth_keys

    if _auth_keys._AUTH_ENABLED:
        await _REQUIRE_ADMIN(request)


@app.get("/admin/untagged-calls", dependencies=[Depends(_operator_when_enforced)])
async def get_untagged_calls(
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
    days: int = 1,
) -> dict:
    """Return untagged-call counts for the past N days (the dashboard's card;
    the session_start hook core's discipline check reads the same counter
    in-process through GET /briefing). Deployment-wide, so operator-only."""
    days = max(1, min(days, 30))  # clamp to [1, 30] to bound the Redis loop
    now = datetime.now(timezone.utc)
    counts: dict[str, int] = {}
    total = 0
    for i in range(days):
        date = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        val = await redis_client.get(f"cortex:untagged_calls:{date}")
        n = int(val) if val else 0
        counts[date] = n
        total += n
    return {"total": total, "by_day": counts}


@app.get("/admin/recall-store-mix", dependencies=[Depends(_operator_when_enforced)])
async def get_recall_store_mix(
    redis_client: Annotated[redis.asyncio.Redis, Depends(get_redis)],
    days: int = 7,
) -> dict:
    """How often the graph leg (and the token budget) shape what recall returns.

    Counts across every workspace, so admin when auth is enforced; the
    anonymous owner on an auth-off box (same gate as /admin/untagged-calls). `graph_share` is the fraction
    of recalls where at least one returned row came from the graph leg (graph-
    only or a graph-boosted vector row) — the production answer to whether
    RECALL_GRAPH_ENABLED should stay on. Covers /memory/recall and its SSE twin.
    """
    days = max(1, min(days, _RECALL_STORE_MIX_RETENTION_DAYS))
    now = datetime.now(timezone.utc)
    fields = (
        "recalls", "recalls_with_graph", "recalls_budget_bound",
        *(f"rows_{s}" for s in _RECALL_STORES),
    )
    totals = {f: 0 for f in fields}
    by_day: dict[str, dict[str, int]] = {}
    for i in range(days):
        date = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        raw = await redis_client.hgetall(f"cortex:recall_store_mix:{date}") or {}
        day = {}
        for f in fields:
            val = raw.get(f) if f in raw else raw.get(f.encode(), 0)
            day[f] = int(val or 0)
            totals[f] += day[f]
        by_day[date] = day
    recalls = totals["recalls"]
    return {
        "days": days,
        "totals": totals,
        "graph_share": round(totals["recalls_with_graph"] / recalls, 4) if recalls else None,
        # Non-streaming recalls only — the SSE path does no token trimming.
        "budget_bound_share": (
            round(totals["recalls_budget_bound"] / recalls, 4) if recalls else None
        ),
        "by_day": by_day,
    }


@app.get("/memory/contributors", dependencies=[_MEMORY_READ])
async def get_memory_contributors(
    request: Request,
    project: str | None = None,
    since: str | None = None,
    limit: int = 10000,
    vector: Annotated[VectorClient, Depends(get_vector)] = None,
) -> list[dict]:
    """Contributor stats grouped by VERIFIED member, inside the caller's view.

    2026-10-04: grouped by ``member_id`` -- written from the verified principal
    (or a verified delegation) -- not by ``agent_id``, the client-chosen
    X-Agent-Id label, which made "who contributed" whatever a client claimed.
    Labels are still reported, as ``agent_labels``. A point with no member is a
    legacy one and belongs to the deployment owner (workspace_migration
    backfills exactly that). The scroll is confined to the caller's workspace
    and to what recall would let the caller see (visibility_should), so counts
    and project names never cross a tenant or a teammate's private sources.
    """
    from collections import defaultdict

    from qdrant_client.models import FieldCondition, Filter, MatchValue

    from app.db.visibility import visibility_should, workspace_condition
    from auth.principal import deployment_owner_member_id, request_principal

    collection = get_settings().QDRANT_COLLECTION
    principal = request_principal(request)

    must_conditions: list = [
        # The caller's workspace; an unattributed (pre-backfill) point is the
        # deployment workspace's, as GET /skills and _load_owned_skill treat it.
        workspace_condition(principal["workspace_id"]),
        Filter(should=visibility_should(principal.get("member_id"))),
    ]
    project = canonical_project(project, get_settings().PROJECT_ALIASES)
    if project:
        must_conditions.append(
            FieldCondition(key="project", match=MatchValue(value=project))
        )
    scroll_filter = Filter(must=must_conditions)

    all_points: list = []
    offset = None
    scrolled = 0
    cap = min(limit, 10000)
    while scrolled < cap:
        batch, offset = await vector._client.scroll(
            collection_name=collection,
            scroll_filter=scroll_filter,
            limit=min(500, cap - scrolled),
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        all_points.extend(batch)
        scrolled += len(batch)
        if offset is None or not batch:
            break

    # Client-side since filter: timestamps are stored as ISO strings
    if since:
        all_points = [
            p for p in all_points
            if (p.payload or {}).get("timestamp") is not None
            and (p.payload or {}).get("timestamp", "") >= since
        ]

    groups: dict[str, dict] = defaultdict(lambda: {
        "memory_count": 0, "projects": set(), "last_active": None,
        "domains": defaultdict(int), "labels": set(),
    })
    owner = deployment_owner_member_id()
    for point in all_points:
        payload = point.payload or {}
        member = payload.get("member_id") or owner
        g = groups[member]
        g["memory_count"] += 1
        label = payload.get("agent_id")
        if label and label != "unknown":
            g["labels"].add(label)
        if payload.get("project"):
            g["projects"].add(payload["project"])
        ts = payload.get("timestamp") or payload.get("created_at")
        if ts and (g["last_active"] is None or ts > g["last_active"]):
            g["last_active"] = ts
        if payload.get("domain"):
            g["domains"][payload["domain"]] += 1

    return [
        {
            "contributor_id": member,
            "member_id": member,
            "agent_labels": sorted(g["labels"]),
            "memory_count": g["memory_count"],
            "projects": sorted(g["projects"]),
            "last_active": g["last_active"],
            "top_domain": max(g["domains"], key=g["domains"].get) if g["domains"] else None,
        }
        for member, g in sorted(groups.items(), key=lambda x: -x[1]["memory_count"])
    ]


def _contributor_line(c: dict) -> str:
    """One handoff line per contributor: the verified member, then its labels."""
    labels = c.get("agent_labels") or []
    who = f"{c['contributor_id']} ({', '.join(labels)})" if labels else c["contributor_id"]
    return (
        f"- {who}: {c['memory_count']} memories, "
        f"last active {c.get('last_active', 'unknown')}, "
        f"top domain: {c.get('top_domain', 'unknown')}"
    )


@app.post("/memory/handoff", dependencies=[_MEMORY_READ])
async def post_memory_handoff(
    request: Request,
    req: HandoffRequest,
    engine: Annotated[RAGEngine, Depends(get_rag_engine)],
) -> dict:
    """Generate team handoff summary for a project."""
    from datetime import timedelta

    from auth.principal import request_principal

    settings = get_settings()
    req.project = canonical_project(req.project, settings.PROJECT_ALIASES) or req.project
    since_dt = datetime.now(timezone.utc) - timedelta(days=req.since_days)

    # Reuse contributor logic via the endpoint function
    vector_client = request.app.state.vector_client
    contributors_data = await get_memory_contributors(
        request=request,
        project=req.project,
        since=since_dt.isoformat(),
        vector=vector_client,
    )
    contributors_text = "\n".join(
        _contributor_line(c) for c in contributors_data
    ) if contributors_data else "(no contributors found)"

    recall_query = ContextQuery(
        task=f"recent work on {req.project}",
        project=req.project,
        top_k=10,
        format="raw",
    )
    # workspace_id was NOT passed here while /memory/recall passed it — so a
    # handoff was the one recall in the system that crossed tenancy.
    #
    # `unattributed_graph="deny"` is the other half, and it is what makes this
    # endpoint actually scoped rather than mostly scoped. `_scope_verdict` can
    # only adjudicate a graph row that names vector memory_ids, and MEASURED on
    # the live graph only 27 of 3859 nodes do (0.7%) — so admitting the
    # unattributable, which is right for `/memory/recall`, leaves a handoff
    # narrating rows it cannot attribute to the project it names. A handoff is
    # a single assertion about one project, not a list of candidate results,
    # and an LLM handed an out-of-scope row will fold it in indistinguishably.
    # Here the unverifiable is refused; see `RAGEngine._scope_verdict`.
    principal = request_principal(request)
    # `viewer` (not member_id) so the narrative's input marks teammates' and
    # unattributed memories as claims without widening the handoff's
    # member-private corpus egress (THREAT-MODEL §5.20).
    recall_resp = await engine.recall(
        recall_query,
        workspace_id=principal["workspace_id"],
        unattributed_graph="deny",
        viewer=principal,
        member_labels=_member_labels(request),
    )

    # An unknown project must SAY it is unknown. Returning a synthesised
    # narrative built from whatever survived retrieval is how a handoff for
    # `__no_such_project_xyz` came back describing another project's work as
    # though it were that project's: the LLM is handed sources and asked for a
    # summary, and it will always write one. This branch was UNREACHABLE while
    # unlinked graph rows were admitted — `sources` was never empty — which is
    # why the two changes ship together rather than either alone.
    if not contributors_data and not recall_resp.sources:
        return {
            "summary": (
                f"No memories found for project '{req.project}' "
                f"in the last {req.since_days} days. Nothing to hand off."
            ),
            "project": req.project,
            "empty": True,
        }

    combined = f"Contributors:\n{contributors_text}\n\nRecent memories:\n{recall_resp.context_block}"
    summary = await synthesize_memories(
        task=(
            "Produce a handoff summary with three sections: "
            "(1) What was done, (2) Open items or incomplete work, "
            "(3) Where to pick up. Be specific. Under 300 words."
        ),
        entries=[{"content": combined, "score": 1.0}],
        llm_base_url=settings.LLM_BASE_URL,
        llm_model=settings.LLM_MODEL,
        llm_api_key=getattr(settings, "LLM_API_KEY", ""),
    )
    return {
        "summary": summary or recall_resp.context_block,
        "project": req.project,
    }


