"""PROJECT_ALIASES: two names for one project find the same memories."""
from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app, get_graph, get_rag_engine, get_redis, get_vector
from app.models import RecallResponse
from app.projects import canonical_project
from app.streaming import _get_redis, create_streaming_router


@pytest.fixture
def aliased(monkeypatch):
    monkeypatch.setattr(get_settings(), "PROJECT_ALIASES", {"firekeephq": "firekeep"})


@pytest.fixture
def stores(aliased):
    vector, graph, engine, redis = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
    vector.upsert.return_value = "vid"
    vector._client.scroll = AsyncMock(return_value=([], None))
    graph.merge_action_log.return_value = "gid"
    engine.recall.return_value = RecallResponse(context_block="", sources=[], score=0.0)

    @asynccontextmanager
    async def _noop(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop
    app.dependency_overrides.update({
        get_vector: lambda: vector, get_graph: lambda: graph,
        get_rag_engine: lambda: engine, get_redis: lambda: redis,
    })
    app.state.vector_client = vector
    try:
        with TestClient(app) as client:
            yield client, vector, engine
    finally:
        app.router.lifespan_context = original
        app.dependency_overrides.clear()


def test_a_name_is_mapped_once_and_others_pass_through():
    aliases = {"a": "b", "b": "c"}
    assert canonical_project(" A ", aliases) == "b"
    assert canonical_project("Other", aliases) == "other"
    assert canonical_project(None, aliases) is None
    assert canonical_project("  ", aliases) is None


def test_the_setting_is_normalized_and_rejects_empty_names():
    assert Settings(PROJECT_ALIASES={" FirekeepHQ ": "Firekeep"}).PROJECT_ALIASES == {"firekeephq": "firekeep"}
    with pytest.raises(ValueError):
        Settings(PROJECT_ALIASES={"x": " "})


def test_a_write_is_filed_under_the_kept_name(stores):
    client, vector, _ = stores
    reply = client.post("/memory/learn", json={"action": "a", "outcome": "b", "project": "FirekeepHQ"})
    assert reply.status_code == 200, reply.text
    assert vector.upsert.await_args.kwargs["metadata"]["project"] == "firekeep"


def test_a_scoped_recall_looks_under_the_kept_name(stores):
    client, _, engine = stores
    assert client.post("/memory/recall", json={"task": "t", "project": "firekeephq"}).status_code == 200
    assert engine.recall.await_args.args[0].project == "firekeep"


def test_contributors_are_filtered_by_the_kept_name(stores):
    client, vector, _ = stores
    assert client.get("/memory/contributors?project=firekeephq").status_code == 200
    must = vector._client.scroll.await_args.kwargs["scroll_filter"].must
    assert [c.match.value for c in must if getattr(c, "key", None) == "project"] == ["firekeep"]


def test_the_streaming_twin_looks_under_the_kept_name(aliased):
    seen = []

    class _Engine:
        async def recall_streaming(self, query, **kwargs):
            seen.append(query.project)
            return
            yield

    # Mounted at startup in the real app, so it gets an app of its own here.
    streaming = FastAPI()
    streaming.include_router(create_streaming_router(rag_engine=_Engine(), graph=None, vector=None))
    streaming.dependency_overrides[_get_redis] = lambda: AsyncMock()
    with TestClient(streaming) as client:
        reply = client.post("/memory/recall/stream", json={"task": "t", "project": "firekeephq"})
    assert reply.status_code == 200, reply.text
    assert seen == ["firekeep"]
