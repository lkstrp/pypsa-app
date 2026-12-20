"""Shared fixtures: env isolation, and the console_app ASGI-over-FakeApp harness."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from console.app import create_app
from console.client import AppClient
from console.config import ConsoleConfig
from console.evals import driver
from console.evals.fidelity import MODES
from console.store.batches import BatchStore
from console.store.db import open_db
from console.store.feedback import FeedbackStore
from console.store.schedules import ScheduleStore
from console.store.sessions import SessionStore
from console.store.spans import SpanStore
from tests.fake_app import FakeApp

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo

_ENV_PREFIXES = ("CONSOLE_", "OTEL_EXPORTER_OTLP_")


@pytest.fixture(autouse=True)
def _clear_console_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts clean: no leaked CONSOLE_/OTEL_EXPORTER_OTLP_* env vars."""
    for key in list(os.environ):
        if key.startswith(_ENV_PREFIXES):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _isolated_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A batch run records into a temp store, never the operator's data dir
    (`~/.pypsa-app-console`).

    Runs after the env clear above (same module, defined later), so it wins."""
    monkeypatch.setenv("CONSOLE_DATA_DIR", str(tmp_path_factory.mktemp("data")))


def fidelity_model(hits: tuple[str, ...] = ()) -> FunctionModel:
    """A scripted fidelity judge: `no` everywhere except the modes in `hits`."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = {
            mode: {"verdict": "yes" if mode in hits else "no", "why": "scripted"}
            for mode in MODES
        }
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)]
        )

    return FunctionModel(function)


def answer_model(verdict: str = "pass", reason: str = "scripted") -> FunctionModel:
    """A scripted answer judge returning one verdict and reason."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = {"verdict": verdict, "reason": reason}
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)]
        )

    return FunctionModel(function)


@pytest.fixture(autouse=True)
def _clean_fidelity_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Interviews never reach a real model for the fidelity judge."""
    monkeypatch.setattr(driver, "FIDELITY_MODEL", fidelity_model())


@pytest.fixture
async def console_app(
    tmp_path: Path,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, FakeApp]]:
    """A console app wired to an in-memory store and a FakeApp, over ASGITransport.

    ASGITransport never runs the lifespan, so `create_app` is handed both
    objects up front - this fixture is that seam.
    """
    config = ConsoleConfig(data_dir=tmp_path)
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    batches = BatchStore(db)
    feedback = FeedbackStore(db, tmp_path / "feedback")
    sessions = SessionStore(db)
    fake = FakeApp()
    async with AppClient(config, transport=fake.transport) as client:
        app = create_app(
            config,
            store=store,
            client=client,
            batches=batches,
            feedback=feedback,
            sessions=sessions,
        )
        app.state.db = db
        app.state.schedules = ScheduleStore(db)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as http_client:
            yield app, http_client, fake
    db.close()


@pytest.fixture(autouse=True)
def _fast_turn_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn is polled every second against the real app, every 10 ms here."""
    monkeypatch.setattr("console.client._TURN_POLL_INTERVAL", 0.01)
