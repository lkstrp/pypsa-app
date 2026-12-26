"""A session over a fixture graph, driven by a scripted model through the turn seam."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from contextgraph import Engine, InMemoryStore, NodeKind
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.runner import ModelRunner, build_runners
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from tests.support.agent import make_turn
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.agent_monitors import add_session
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import pytest
    from sqlalchemy.orm import Session

    from contextgraph import Graph
    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.services.assistant.turn_input import TurnInput


class Probe:
    """What the scripted model does, and what its requests offered."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.plan: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[list[ModelMessage]] = []
        self.tools: list[set[str]] = []
        self.schemas: list[dict[str, Any]] = []
        self.on_request: Callable[[], None] | None = None


PROBE = Probe()


def _script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    PROBE.requests.append(list(messages))
    PROBE.tools.append({t.name for t in info.function_tools})
    PROBE.schemas.append(
        {t.name: t.parameters_json_schema for t in info.function_tools}
    )
    if PROBE.on_request is not None:
        PROBE.on_request()
    step = len(PROBE.requests) - 1
    if step < len(PROBE.plan):
        name, args = PROBE.plan[step]
        return ModelResponse(parts=[ToolCallPart(name, args)])
    return ModelResponse(parts=[TextPart("done")])


def _model(config: Any) -> FunctionModel:
    del config

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        response = _script(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name, json_args=json.dumps(part.args)
                    )
                }

    return FunctionModel(stream_function=stream)


class World:
    def __init__(
        self,
        db: Session,
        graph: Graph,
        monkeypatch: pytest.MonkeyPatch,
        *,
        start: str = "a",
        families: tuple[Any, ...] = (),
    ):
        settings_override(
            mode="server",
            agent={"llm_api_key": "sk-test", "model_tiers": {"standard": "test"}},
        )
        seed_agent_models(db, "test")
        patch_build_model(monkeypatch, _model)
        self.db = db
        self.graph = graph
        self.user = add_user(db)
        self.project = add_project(db, self.user)
        self.row = add_session(db, self.user, self.project)
        self.row.graph_state = (
            Engine(graph, InMemoryStore())
            .start(start, session_id=str(self.row.id))
            .state.model_dump(mode="json")
        )
        db.commit()
        tree = SimpleNamespace(family_ids=frozenset(f.toolset.id for f in families))
        built = build_runners(graph, families=families, tree=tree)
        runner = built[NodeKind.INTERACTIVE]
        assert isinstance(runner, ModelRunner)
        self.runner = runner

    def session(self) -> Any:
        self.db.expire_all()
        engine = Engine(
            self.graph, DbSessionStore(self.db), threads=MessageThreads(self.db)
        )
        return engine.open(str(self.row.id))

    def turn(self, step_id: str = "s1", node_id: str = "a", **fields: Any) -> TurnInput:
        message = AgentMessage(
            session_id=self.row.id, role="assistant", parts={}, step_id=step_id
        )
        self.db.add(message)
        self.db.commit()
        return make_turn(
            session_id=self.row.id,
            message_id=message.id,
            user_id=self.user.id,
            project_id=self.project.id,
            step_id=step_id,
            node_id=node_id,
            **fields,
        )

    async def run(self, turn: TurnInput) -> list[Any]:
        deps: TurnDeps = turn_deps(turn, None)
        return [s async for s in self.runner.run(turn, deps)]
