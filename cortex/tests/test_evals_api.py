"""Tests for eval REST API trigger provenance."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.evals.api import create_evals_router
from app.evals.models import EvalResult


@pytest.mark.asyncio
async def test_compute_endpoint_forwards_lifecycle_trigger():
    async def get_replay_redis():
        return None

    router = create_evals_router(get_replay_redis)
    route = next(
        route
        for route in router.routes
        if getattr(route, "path", None) == "/evals/sessions/{session_id}/compute"
    )
    replay_redis = AsyncMock()
    compute_session_eval = AsyncMock(
        return_value=EvalResult(session_id="s1", trigger="session_complete")
    )

    with patch("app.evals.api.compute_session_eval", new=compute_session_eval):
        response = await route.endpoint(
            session_id="s1",
            request=MagicMock(),
            r=replay_redis,
            identity={"scopes": ["admin"]},
            trigger="session_complete",
            task_result=None,
        )

    compute_session_eval.assert_awaited_once_with(
        replay_redis,
        "s1",
        trigger="session_complete",
        task_result_hint=None,
    )
    assert response["trigger"] == "session_complete"
