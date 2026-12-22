"""A healthcheck runs forever, so it must not start a JVM every ten seconds.

Neo4j's check was `cypher-shell ... RETURN 1`. On the live 4-core host it took
4.4-5.1s per run and overlapped ~40% of the time, starving the embedding model that
every recall waits on (2026-12-22).
"""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FILES = ["docker-compose.yml", "benchmarks/memory/docker-compose.bench.yml"]


@pytest.mark.parametrize("name", FILES)
def test_neo4j_healthcheck_does_not_start_a_jvm(name):
    compose = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
    test = " ".join(compose["services"]["neo4j"]["healthcheck"]["test"])
    assert "cypher-shell" not in test
    assert "localhost:7474" in test
