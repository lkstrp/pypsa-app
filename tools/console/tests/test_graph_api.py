"""Graph definitions, seen on spans at the receiver, fetched and served by hash."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING

import httpx
import pytest

from console.app import create_app
from console.client import AppClient
from console.config import ConsoleConfig
from console.store.spans import ATTR_GRAPH_HASH
from tests.fake_app import FakeApp, graph_body
from tests.helpers.otlp import node_span, post_spans

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from console.store.spans import SpanRecord

_GRAPH_PATH = "/api/v1/agent/graph"


def _shows(digest: str, index: int = 1) -> SpanRecord:
    """A lone node span showing the graph `digest`."""
    return replace(
        node_span("s1"),
        span_id=f"{index:016x}",
        attributes={ATTR_GRAPH_HASH: digest},
    )


async def _see(app: FastAPI, http_client: httpx.AsyncClient, *hashes: str) -> None:
    """Post one batch of spans showing `hashes` and let a started fetch finish."""
    spans = [_shows(digest, index) for index, digest in enumerate(hashes, 1)]
    await post_spans(http_client, spans)
    if app.state.fetcher.task is not None:
        await app.state.fetcher.task


async def test_an_unknown_hash_is_fetched_once_and_served(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = console_app

    await _see(app, http_client, "h1", "h1")

    response = await http_client.get("/api/graph/definitions/h1")
    assert response.json() == graph_body("h1")
    assert fake.calls.count(("GET", _GRAPH_PATH)) == 1


def _graph_calls(fake: FakeApp) -> int:
    return fake.calls.count(("GET", _GRAPH_PATH))


async def _listed(http_client: httpx.AsyncClient) -> list[str]:
    response = await http_client.get("/api/graph/definitions")
    return [version["hash"] for version in response.json()]


async def test_a_held_hash_triggers_no_app_call(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = console_app
    await _see(app, http_client, "h1")

    await _see(app, http_client, "h1")

    assert _graph_calls(fake) == 1


async def test_spans_without_a_graph_hash_trigger_no_app_call(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = console_app

    await post_spans(http_client, [node_span("s1")])

    assert app.state.fetcher.task is None
    assert _graph_calls(fake) == 0


async def test_the_list_counts_nodes_and_edges(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    await _see(app, http_client, "h1")

    response = await http_client.get("/api/graph/definitions")

    [version] = response.json()
    assert (version["hash"], version["nodes"], version["edges"]) == ("h1", 2, 1)
    assert version["first_seen"] == version["last_seen"]


async def test_after_a_rollback_the_older_hash_leads_the_list(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = console_app
    await _see(app, http_client, "h1")
    fake.graph = graph_body("h2")
    await _see(app, http_client, "h2")
    assert await _listed(http_client) == ["h2", "h1"]

    await _see(app, http_client, "h1")

    assert await _listed(http_client) == ["h1", "h2"]
    assert _graph_calls(fake) == 2


async def test_another_served_hash_is_stored_as_served_and_the_wanted_one_retried(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, http_client, fake = console_app
    fake.graph = graph_body("h2")

    with caplog.at_level(logging.WARNING, logger="console.ingest.definitions"):
        await _see(app, http_client, "h1")

    assert "fetch for h1 failed: the app serves h2" in caplog.text
    assert await _listed(http_client) == ["h2"]
    response = await http_client.get("/api/graph/definitions/h1")
    assert response.status_code == httpx.codes.NOT_FOUND
    fake.graph = graph_body("h1")
    await _see(app, http_client, "h1")
    assert _graph_calls(fake) == 2
    assert sorted(await _listed(http_client)) == ["h1", "h2"]


@pytest.mark.parametrize(
    ("failure", "logged"),
    [
        (403, "lacks admin rights"),
        (500, "500: graph failed"),
        ({"hash": "h1"}, "Field required"),
    ],
    ids=["forbidden", "server-error", "invalid-body"],
)
async def test_a_failed_fetch_is_logged_and_the_next_span_fetches_again(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
    caplog: pytest.LogCaptureFixture,
    failure: int | dict[str, str],
    logged: str,
) -> None:
    app, http_client, fake = console_app
    fake.graph = failure

    with caplog.at_level(logging.WARNING, logger="console.ingest.definitions"):
        await _see(app, http_client, "h1")

    [record] = caplog.records
    assert "h1" in record.getMessage()
    assert logged in record.getMessage()
    assert await _listed(http_client) == []
    fake.graph = graph_body("h1")
    await _see(app, http_client, "h1")
    assert await _listed(http_client) == ["h1"]


async def test_an_unreachable_app_is_logged(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, http_client, fake = console_app
    fake.unreachable = True

    with caplog.at_level(logging.WARNING, logger="console.ingest.definitions"):
        await _see(app, http_client, "h1")

    assert "unreachable" in caplog.text


async def test_batches_during_a_slow_fetch_do_not_wait_and_start_no_second_one(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = console_app
    fake.graph_gate = asyncio.Event()

    async with asyncio.timeout(5):
        await post_spans(http_client, [_shows("h1")])
        await post_spans(http_client, [_shows("h1")])
        fake.graph_gate.set()
        await app.state.fetcher.task

    assert _graph_calls(fake) == 1
    assert await _listed(http_client) == ["h1"]


async def test_shutdown_cancels_a_running_fetch(tmp_path: Path) -> None:
    fake = FakeApp()
    fake.graph_gate = asyncio.Event()
    config = ConsoleConfig(data_dir=tmp_path)
    async with AppClient(config, transport=fake.transport) as client:
        app = create_app(config, client=client)
        async with (
            asyncio.timeout(5),
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as http_client,
        ):
            await post_spans(http_client, [_shows("h1")])

    assert app.state.fetcher.task.cancelled()


async def test_shutdown_survives_a_failed_definition_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeApp()
    fake.graph = graph_body("h1")
    config = ConsoleConfig(data_dir=tmp_path)

    def locked(*_args: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    async with AppClient(config, transport=fake.transport) as client:
        app = create_app(config, client=client)
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            monkeypatch.setattr(app.state.graphs, "put", locked)
            app.state.fetcher.start({"h1"}, 0)
            await asyncio.wait({app.state.fetcher.task})

    assert isinstance(app.state.fetcher.task.exception(), sqlite3.OperationalError)


async def test_an_unknown_hash_is_a_404(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = console_app

    response = await http_client.get("/api/graph/definitions/nope")

    assert response.status_code == httpx.codes.NOT_FOUND
