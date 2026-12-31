"""Shared assistant-connection test seams."""

from collections.abc import Callable

import pytest
from pydantic_ai.models import Model
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.services.assistant.turn_types import ModelConfig


def patch_build_model(
    monkeypatch: pytest.MonkeyPatch,
    model: Model | Callable[[ModelConfig], Model],
) -> None:
    """Patch `agent.model.build_model`, the one seam every turn, title, compaction
    and subagent goes through.

    A bare `Model` answers every config, a callable maps the `ModelConfig` to a model.
    """
    build = model if callable(model) else lambda _config: model
    monkeypatch.setattr("pypsa_app.backend.agent.model.build_model", build)


def seed_agent_models(db: Session, *ids: str) -> None:
    """Insert one enabled `AgentModel` row per id."""
    for model_id in ids:
        db.add(AgentModel(id=model_id))
    db.commit()


def forbid_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace `httpx.Client` and `httpx.AsyncClient` with a class whose constructor
    raises, so off-network tests fail on the first call."""

    class _Forbidden:
        def __init__(self, *args: object, **kwargs: object) -> None:
            msg = "this test runs off the network"
            raise AssertionError(msg)

    monkeypatch.setattr("httpx.Client", _Forbidden)
    monkeypatch.setattr("httpx.AsyncClient", _Forbidden)
