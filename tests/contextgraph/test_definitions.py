"""The definitions reject a malformed node when its file is imported."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, ValidationError

from contextgraph import (
    Autonomous,
    Fields,
    Interactive,
    Job,
    Next,
    Node,
    NodeKind,
    Spawn,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from contextgraph import Facts


class Accepts(Fields):
    study_type: str


def _unplanned(scope: Mapping[str, object], facts: Facts) -> bool:
    return "plan" not in scope


def test_a_well_formed_node_builds() -> None:
    node = Interactive(
        id="plan",
        entry=True,
        accepts=Accepts,
        reads=("study_type",),
        writes=("plan",),
        next=(Next("run", when=_unplanned),),
        spawn=(Spawn("investigate", blocking=False),),
        report=Accepts,
    )
    assert node.next[0].target == "run"
    assert node.next[0].when is _unplanned
    assert node.spawn[0].blocking is False
    assert node.accepts is Accepts


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"colour": "red"}, id="unknown-keyword"),
        pytest.param({"reads": ["study_type"]}, id="list-for-reads"),
        pytest.param({"next": [Next("x")]}, id="list-for-next"),
        pytest.param({"accepts": dict}, id="accepts-not-fields"),
        pytest.param({"report": BaseModel}, id="report-plain-basemodel"),
        pytest.param({"next": (Next("x"), Next("x"))}, id="duplicate-next"),
        pytest.param(
            {"spawn": (Spawn("x", blocking=True), Spawn("x", blocking=False))},
            id="duplicate-spawn",
        ),
        pytest.param({"reads": ("k", "k")}, id="duplicate-read"),
        pytest.param({"writes": ("k", "k")}, id="duplicate-write"),
        pytest.param({"id": "Plan"}, id="id-pattern"),
        pytest.param({"facts": ("Bundle-Hash",)}, id="fact-pattern"),
        pytest.param({"facts": ("ready", "ready")}, id="duplicate-fact"),
        pytest.param({"facts": ["ready"]}, id="list-for-facts"),
    ],
)
def test_malformed_node_raises(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Interactive(**{"id": "plan", **kwargs})


def test_when_must_be_callable() -> None:
    with pytest.raises(ValidationError):
        Next("x", when="always")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Spawn("x", blocking=True, when=1)  # type: ignore[arg-type]


def test_node_itself_cannot_be_built() -> None:
    with pytest.raises(ValidationError, match="abstract"):
        Node(id="plan")


def test_spawn_needs_blocking() -> None:
    with pytest.raises(TypeError):
        Spawn("x")  # type: ignore[call-arg]


def test_next_takes_its_target_positionally() -> None:
    assert Next("x").target == "x"
    assert Next("x").when is None


def test_same_target_on_next_and_spawn() -> None:
    node = Interactive(id="plan", next=(Next("x"),), spawn=(Spawn("x", blocking=True),))
    assert node.next[0].target == node.spawn[0].target == "x"


def test_node_is_frozen() -> None:
    node = Interactive(id="plan")
    with pytest.raises(ValidationError):
        node.entry = True


@pytest.mark.parametrize(
    ("cls", "kind"),
    [
        (Interactive, NodeKind.INTERACTIVE),
        (Autonomous, NodeKind.AUTONOMOUS),
        (Job, NodeKind.JOB),
    ],
)
def test_kind_per_subclass(cls: type[Node], kind: NodeKind) -> None:
    assert cls(id="n").kind is kind


def test_tools_pass_through_untouched() -> None:
    tool = object()
    assert Job(id="n", tools=(tool,)).tools[0] is tool


def test_job_keeps_its_run_reference() -> None:
    def code() -> None: ...

    assert Job(id="n", run=code).run is code
    assert Job(id="n").run is None


def test_a_model_node_has_no_run_slot() -> None:
    with pytest.raises(ValidationError):
        Autonomous(id="n", run=print)
