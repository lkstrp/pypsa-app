"""A chat session on the real graph over a local checkout, and its scripted model."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.study.lifecycle import open_study_of
from tests.support.agent import call_delta
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.agent_monitors import add_session
from tests.support.study import (
    ALPHA_URL,
    GOOD_SPECS,
    local_git_repo,
    registered_project,
    settle_all,
    stage_of,
    study_for,
)
from tests.support.users import admin_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    import pytest
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Study


class ScriptedModel:
    """Streams the calls of `plan` in order, then text, and records its requests."""

    def __init__(self) -> None:
        self.plan: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[list[ModelMessage]] = []
        self.tools: list[set[str]] = []

    def build(self, _config: object) -> FunctionModel:
        return FunctionModel(self._answer, stream_function=self._stream)

    def _record(self, messages: list[ModelMessage], info: AgentInfo) -> None:
        self.requests.append(list(messages))
        self.tools.append({t.name for t in info.function_tools})

    def _answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self._record(messages, info)
        return ModelResponse(parts=[TextPart("done")])

    async def _stream(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        self._record(messages, info)
        yield call_delta(*self.plan.pop(0)) if self.plan else "done"


class StudyChat:
    """A session started at `chat`, moved through the study's stages by its edges."""

    def __init__(
        self,
        db: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        workflow_url: str = ALPHA_URL,
    ) -> None:
        self.db = db
        self.model = ScriptedModel()
        seed_agent_models(db, "test")
        patch_build_model(monkeypatch, self.model.build)
        self.repo = local_git_repo(tmp_path)
        self.user = admin_user(db)
        self.project = registered_project(db, self.user, self.repo, workflow_url)
        # The test flush hook starts the document at `chat`, as creation does.
        self.row = add_session(db, self.user, self.project)

    def engine_session(self) -> Any:
        self.db.expire_all()
        return chat_engine(self.db).open(str(self.row.id))

    def holder(self) -> str:
        return self.engine_session().holder()

    def node(self) -> str:
        session = self.engine_session()
        return session.step(session.holder()).node_id

    def move(
        self, step_id: str, target: str, fields: dict[str, Any] | None = None
    ) -> str:
        """Take an edge through the engine, as a turn's tool would, and commit."""
        self.engine_session().take_next(step_id, target, fields or {}, None)
        self.db.commit()
        return self.holder()

    def specs_ready(self) -> Study:
        study = open_study_of(self.db, self.row.id) or study_for(self.db, self.row)
        settle_all(self.db, study, GOOD_SPECS)
        assert stage_of(self.db, self.row) == "pre-bundle"
        return study
