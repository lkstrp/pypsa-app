"""Shared fakes and builders for the loop tests."""

import json
import uuid

import pytest
from pydantic_ai.tools import ToolDefinition

from pypsa_app.backend.agent import networks_tools
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.assistant.results import (
    AgentRunCreatedResponse,
)
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from tests.support.agent import exec_turn, make_turn
from tests.support.agent_services import stub_service

USER_ID = uuid.UUID("0000beef-0000-0000-0000-000000000000")


PROJECT_ID = uuid.UUID("dead0000-0000-0000-0000-000000000000")


SESSION_ID = uuid.UUID("5e550000-0000-0000-0000-000000000000")


CHAT = ModelConfig(
    model="claude-sonnet-4-5",
    api_key="k",
    base_url="https://api.anthropic.com/v1/",
)


def _request(
    prompt: str = "list my networks",
    history: list | None = None,
    skills: list[str] | None = None,
    monitors: MonitorContext | None = None,
) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt=prompt,
        history=history or [],
        skills=skills or [],
        monitors=monitors or MonitorContext(),
        model=CHAT,
    )


def _exec_request(
    project: ProjectDirInfo | None = None, skills: list[str] | None = None
) -> TurnInput:
    fields = {"project": project} if project else {}
    return exec_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        skills=skills or [],
        model=CHAT,
        **fields,
    )


def _created(name: str = "config.yaml") -> AgentRunCreatedResponse:
    return AgentRunCreatedResponse(
        run_id=RUN_ID, status="queued", name=name, monitor_id=MONITOR_ID
    )


RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


NETWORKS = ProjectNetworkListResponse(
    data=[
        NetworkEntry(
            path="results/a.record", state="ready", name="scenario-a", origin="upload"
        )
    ]
)


def _stub_networks(monkeypatch: pytest.MonkeyPatch):
    return stub_service(
        monkeypatch, networks_tools, "list_project_networks", returns=NETWORKS
    )


ToolDef = tuple[str, str, str]


def tool_defs(tools: list[ToolDefinition]) -> list[ToolDef]:
    """Each tool as the model receives it: name, description and the parameter
    schema as canonical JSON, in request order."""
    return [
        (
            t.name,
            t.description or "",
            json.dumps(t.parameters_json_schema, sort_keys=True),
        )
        for t in tools
    ]
