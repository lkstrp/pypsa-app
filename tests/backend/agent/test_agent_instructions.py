"""The rendered system message: golden snapshot, budget, structure, drift, order."""

import os
import re
from pathlib import Path

import pytest

from pypsa_app.backend.agent import instructions
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.instructions import received_instructions
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.agent import StagePane
from pypsa_app.backend.services.assistant.turn_types import (
    ArmedMonitor,
    BackendInfo,
    MonitorContext,
    ProjectDirInfo,
    ProjectNetworkInfo,
)
from tests.support.agent import (
    backticked_tool_mentions,
    bare_deps,
    chat_prose,
    instructions_text,
    local_exec,
    run_context,
    tool_names,
)
from tests.support.knowledge import fixture_knowledge, fixture_policy

TESTS = Path(__file__).parents[2]
SNAPSHOT = TESTS / "fixtures" / "context" / "rendered-maximal.md"
AGENT_PACKAGE = TESTS.parent / "src" / "pypsa_app" / "backend" / "agent"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

# The handover line is rendered where the worker builds the sink.
HANDOVER_RENDERER = AGENT_PACKAGE.parents[1] / "worker" / "jobs" / "turn.py"
_RENDER_CALL = re.compile(r"""TREE\.render\(\s*["']([\w-]+)["']""")


def maximal_deps(**fields: object) -> TurnDeps:
    """Every family on, a study the user asked for, every per-turn block present."""
    config = {
        "project": ProjectDirInfo(
            project_id=PROJECT_ID,
            folder_kind="checkout",
            workflow_url="http://repo",
            model_id="pypsa-eur",
            workdir="/projects/maximal",
            specs_block=(
                "- question (text, due scoping): settled: 2030 heat\n"
                "- topic_card (text, required before bundle): settled: heat-pumps -- "
                "The user asked what heat pumps do to the power system."
            ),
            networks=[
                ProjectNetworkInfo(
                    path="results/base.record", name="base", state="ready"
                ),
                ProjectNetworkInfo(
                    path="resources/step.record", name="step", state="available"
                ),
            ],
        ),
        "exec": local_exec(),
        "knowledge": fixture_knowledge(),
        "policy": fixture_policy(),
        "local_mode": True,
        "feedback_enabled": True,
        "backends": [
            BackendInfo(name="local", type="local", default=True),
            BackendInfo(name="zecm", type="slurm-ssh", default=False),
        ],
        "monitors": MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    subject_id="run-1",
                    name="base.yaml",
                    started_at="2026-10-29T10:00:00",
                    deadline=None,
                )
            ],
            notes=["monitor mon-0 on run run-0 was cleared"],
        ),
        "view_line": (
            "The user's stage has 2 groups. The last-used group is group 1.\n"
            "group 1 (left, main, last used):\n"
            '- report "Scenario notes", address report:scenario-notes '
            "(shown, open at #results/energy-flows)\n"
            '- network "base.nc", address network:results/base.nc\n'
            "group 2 (right, side):\n"
            '- map "main", address map:main (shown, placed by the assistant)'
        ),
        "halt": None,
    }
    config.update(fields)
    return bare_deps(**config)


async def test_rendered_prompt_matches_the_snapshot() -> None:
    # the file ends in one newline, which the end-of-file hook insists on
    text = await instructions_text(maximal_deps()) + "\n"
    if os.environ.get("UPDATE_SNAPSHOT") == "1":
        SNAPSHOT.write_text(text)
        return
    assert text == SNAPSHOT.read_text(), (
        "the rendered prompt changed; review the diff and rerun with "
        "UPDATE_SNAPSHOT=1 to rewrite tests/fixtures/context/rendered-maximal.md"
    )


async def test_rendered_prompt_stays_under_the_line_budget() -> None:
    text = await instructions_text(maximal_deps())
    assert len(text.splitlines()) < 560


def test_every_fragment_is_rendered_exactly_once_in_the_package() -> None:
    found: list[str] = []
    for path in [*sorted(AGENT_PACKAGE.rglob("*.py")), HANDOVER_RENDERER]:
        found += _RENDER_CALL.findall(path.read_text())
    unknown = set(found) - TREE.fragment_names
    assert not unknown
    for name in sorted(TREE.fragment_names):
        assert found.count(name) == 1, name


_FAMILY_DEPS = {
    "exec": lambda: bare_deps(exec=local_exec()),
    "knowledge": lambda: bare_deps(knowledge=fixture_knowledge()),
    "katalog": lambda: bare_deps(
        project=ProjectDirInfo(project_id=PROJECT_ID, workdir="", model_id="alpha")
    ),
    "policy": lambda: bare_deps(policy=fixture_policy()),
    "backends": lambda: bare_deps(local_mode=True),
    "feedback": lambda: bare_deps(feedback_enabled=True),
    "stage": lambda: bare_deps(
        stage=StagePane(type="pane", tabs=[{"kind": "map", "id": "m"}], active=0),
        view_line="The user's stage has 1 pane.",
    ),
}


# The study families live on a study node holding them, results the widest.
_FAMILY_NODE = {
    "study_specs": "study_results",
    "study_bundle": "study_bundle",
    "study_change": "study_change",
    "study_close": "study_results",
}

# charts names `get_input_figures` only when the knowledge tools are shown, knowledge
# names the Katalog's tools for a bound model.
_HEDGED = {
    "charts": {"get_input_figures"},
    "knowledge": {"find_runs", "attach_run"},
}


@pytest.mark.parametrize("family", FAMILIES, ids=lambda f: f.toolset.id)
async def test_family_text_names_only_tools_its_turn_offers(family) -> None:
    family_id = family.toolset.id
    deps = _FAMILY_DEPS.get(family_id, bare_deps)()
    mentioned = backticked_tool_mentions(TREE.family(family_id)) - _HEDGED.get(
        family_id, set()
    )
    node_id = _FAMILY_NODE.get(family_id, "chat")
    assert mentioned <= await tool_names(deps, node_id), family_id


async def test_primary_names_only_always_on_tools() -> None:
    mentioned = backticked_tool_mentions(chat_prose())
    assert mentioned <= await tool_names(bare_deps())


def test_off_texts_name_no_tool() -> None:
    for family in FAMILIES:
        family_id = family.toolset.id
        off = TREE.family_off(family_id)
        if off is not None:
            assert not backticked_tool_mentions(off), family_id


async def test_diagnosis_guidance_renders_with_exec() -> None:
    deps = bare_deps(exec=local_exec())

    text = await instructions_text(deps)

    assert "diagnosis" in await tool_names(deps)
    assert "wait for the user's" in text
    assert "wait for the user's" not in await instructions_text(bare_deps())


async def test_the_card_index_follows_the_families_and_the_fragments_follow_it() -> (
    None
):
    text = await instructions_text(bare_deps(knowledge=fixture_knowledge()))

    index = text.index("Card index for alpha")
    assert text.index(TREE.family("knowledge")) < index
    assert "- alpha: Onshore wind expansion" in text[index:]
    first = text.index("Alpha reads its cutouts")
    second = text.index("Alpha solves with highs")
    assert index < first < second


async def test_the_card_index_and_model_fragments_are_absent_without_a_handle() -> None:
    text = await instructions_text(bare_deps())

    assert "Card index for" not in text
    assert "Alpha reads its cutouts" not in text


def test_model_context_instructions_is_none_without_a_fragment() -> None:
    deps = bare_deps(knowledge=fixture_knowledge(model=None))
    assert instructions.model_context_instructions(run_context(deps)) is None


def test_received_instructions_leave_out_the_watch_handles() -> None:
    deps = bare_deps(
        node_id="study_scope",
        received={"topic": "heat-pumps", "settled": None, "watches": ["b1", "b2"]},
    )

    text = received_instructions(run_context(deps))

    assert text is not None
    assert "heat-pumps" in text
    assert "watches" not in text
    assert "b1" not in text


def test_a_handover_of_only_watch_handles_renders_nothing() -> None:
    deps = bare_deps(node_id="chat", received={"watches": ["b1"]})

    assert received_instructions(run_context(deps)) is None


def _project_text(**fields: object) -> str:
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir="/x", **fields)
    return instructions.project_instructions(run_context(bare_deps(project=project)))


def test_a_checkout_without_an_origin_names_its_commit() -> None:
    text = _project_text(folder_kind="checkout", workflow_sha="abc123")

    assert "git checkout without a remote" in text
    assert "abc123" in text
    assert "empty" not in text


@pytest.mark.parametrize("inside", [False, True])
def test_a_plain_folder_names_what_needs_git(*, inside: bool) -> None:
    text = _project_text(folder_kind="plain", inside_repository=inside)

    assert "Runs, diffs and undo need a git repository with a commit" in text
    assert "`git init` unless the user asks" in text
    assert ("repository's root" in text) is inside
    assert "empty" not in text


def test_the_networks_cap_leaves_out_no_ready_one() -> None:
    deps = maximal_deps()
    deps.project.networks[:] = [
        *(
            ProjectNetworkInfo(path=f"a{i}.record", name="a", state="available")
            for i in range(30)
        ),
        ProjectNetworkInfo(path="solved.record", name="solved", state="ready"),
    ]

    text = instructions.networks_instructions(run_context(deps))

    assert "- solved.record (ready)" in text


def test_a_network_name_stays_on_its_line() -> None:
    deps = maximal_deps()
    deps.project.networks[:] = [
        ProjectNetworkInfo(path="a\nNew line.record", name="a", state="available")
    ]

    text = instructions.networks_instructions(run_context(deps))

    assert text.splitlines()[-1] == r"- a\nNew line.record (available)"
