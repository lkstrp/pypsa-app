"""Tool effects ride in pydantic-ai tool metadata, declared once at registration."""

from typing import Any

import pytest
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, FunctionToolset
from pydantic_ai.toolsets.wrapper import WrapperToolset

from contextgraph import NodeKind
from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.agent.next_tools import next_tools
from pypsa_app.backend.agent.runner import ModelRunner, runners
from pypsa_app.backend.schemas.agent import CallTarget, ChartPart, GraphNode, TablePart
from pypsa_app.backend.services.assistant.graph import chat_graph


def _probe_toolset() -> FunctionToolset[Any]:
    toolset: FunctionToolset[Any] = FunctionToolset(id="probe")

    @effects.tool(toolset, touches=frozenset({"runs", "session"}), part=ChartPart)
    async def probe() -> str:
        return ""

    return toolset


def test_registration_writes_effects_into_tool_metadata() -> None:
    tool_def = _probe_toolset().tools["probe"].tool_def
    assert tool_def.metadata == {"touches": ["runs", "session"], "part": "chart"}


def test_of_reads_the_declared_effects() -> None:
    tool_def = _probe_toolset().tools["probe"].tool_def
    assert effects.of(tool_def) == Effects(("runs", "session"), ChartPart)


def test_of_reads_the_node_a_handover_leads_to() -> None:
    tool = next_tools(chat_graph(), "study_scope").tools["study_bundle"]
    node = GraphNode(id="study_bundle", title="Bundle")
    assert effects.of(tool.tool_def).target == CallTarget(edge="next", node=node)


def test_of_raises_on_a_definition_without_metadata() -> None:
    toolset: FunctionToolset[Any] = FunctionToolset()

    async def bare() -> str:
        return ""

    toolset.add_function(bare)
    with pytest.raises(RuntimeError, match="bare"):
        effects.of(toolset.tools["bare"].tool_def)


def _function_toolsets(toolset: AbstractToolset[Any]) -> list[FunctionToolset[Any]]:
    if isinstance(toolset, FunctionToolset):
        return [toolset]
    if isinstance(toolset, WrapperToolset):
        return _function_toolsets(toolset.wrapped)
    if isinstance(toolset, CombinedToolset):
        return [f for t in toolset.toolsets for f in _function_toolsets(t)]
    msg = f"unrecognised toolset type {type(toolset).__name__}"
    raise AssertionError(msg)


def test_every_registered_tool_declares_effects() -> None:
    # One runner holds chat and every node, so a new node is checked on its own.
    runner = runners()[NodeKind.AUTONOMOUS]
    assert isinstance(runner, ModelRunner)
    assert len(runner.agents) > 1
    roots = [t for agent in runner.agents.values() for t in agent.toolsets]
    found = [f for t in roots for f in _function_toolsets(t)]
    assert found
    for toolset in found:
        assert toolset.id, "a FunctionToolset on an agent needs a non-empty id"
        for tool in toolset.tools.values():
            effects.of(tool.tool_def)


def test_chart_ref_part_is_a_registered_part_kind() -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart

    assert effects._PARTS["chart-ref"] is ChartRefPart


def test_table_part_is_a_registered_part_kind() -> None:
    assert effects._PARTS["table"] is TablePart


def test_the_document_listing_and_report_creating_tools_declare_their_effects() -> None:
    from pypsa_app.backend.agent.documents_tools import toolset
    from pypsa_app.backend.schemas.agent import DocumentRefPart

    listing = effects.of(toolset.tools["list_documents"].tool_def)
    assert listing == Effects((), None)
    creating = effects.of(toolset.tools["create_report"].tool_def)
    assert set(creating.touches) == {"documents", "project-contents"}
    assert creating.part is DocumentRefPart


def test_the_stage_tools_declare_the_layout_part() -> None:
    from pypsa_app.backend.agent.stage_tools import toolset
    from pypsa_app.backend.schemas.agent import LayoutPart

    for name in ("show_on_stage",):
        assert effects.of(toolset.tools[name].tool_def) == Effects((), LayoutPart)


def test_the_stage_tools_run_as_sequential_barriers() -> None:
    # Both share one plan and return snapshots of it; parallel calls can deliver
    # an older snapshot last and overwrite the turn's one layout part.
    from pypsa_app.backend.agent.stage_tools import toolset

    for name in ("show_on_stage",):
        assert toolset.tools[name].tool_def.sequential


def test_tools_are_not_sequential_by_default() -> None:
    assert not _probe_toolset().tools["probe"].tool_def.sequential
