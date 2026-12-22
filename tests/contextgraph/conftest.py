"""Fixtures shared by the session engine tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from contextgraph import Engine, Graph, InMemoryStore, Session, load_graph

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"


@pytest.fixture(scope="module")
def graph() -> Graph:
    return load_graph(FIXTURES / "session")


@pytest.fixture
def engine(graph: Graph) -> Engine:
    return Engine(graph, InMemoryStore())


@pytest.fixture
def session(engine: Engine) -> Session:
    return engine.start("home")


@pytest.fixture(scope="module")
def today() -> Graph:
    return load_graph(FIXTURES / "today")
