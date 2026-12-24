"""The definitions reject a malformed node when its file is imported."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, ValidationError

from contextgraph import (
    Autonomous,
    Fields,
    Handle,
    Interactive,
    Job,
    Next,
    Node,
    NodeKind,
    Spawn,
)
from contextgraph.nodes import HandleField, handle_fields

if TYPE_CHECKING:
    from contextgraph import Facts, StepView


class Accepts(Fields):
    study_type: str


def _unplanned(view: StepView, facts: Facts) -> bool:
    return "plan" not in view.values


def test_a_well_formed_node_builds() -> None:
    node = Interactive(
        id="plan",
        entry=True,
        accepts=Accepts,
        writes=("plan",),
        next=(Next("run", when=_unplanned),),
        spawn=(Spawn("investigate", blocking=False, report=Accepts),),
        report=Accepts,
    )
    assert node.next[0].target == "run"
    assert node.next[0].when is _unplanned
    assert node.spawn[0].blocking is False
    assert node.accepts is Accepts


def test_a_node_builds_with_and_without_a_title() -> None:
    assert Interactive(id="plan", title="Plan").title == "Plan"
    assert Interactive(id="plan").title is None


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"colour": "red"}, id="unknown-keyword"),
        pytest.param({"reads": ("study_type",)}, id="reads-is-gone"),
        pytest.param({"next": [Next("x")]}, id="list-for-next"),
        pytest.param({"accepts": dict}, id="accepts-not-fields"),
        pytest.param({"report": BaseModel}, id="report-plain-basemodel"),
        pytest.param({"next": (Next("x"), Next("x"))}, id="duplicate-next"),
        pytest.param(
            {
                "spawn": (
                    Spawn("x", blocking=True, report=Accepts),
                    Spawn("x", blocking=False, report=Accepts),
                )
            },
            id="duplicate-spawn",
        ),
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
        Next("x", when="always")
    with pytest.raises(ValidationError):
        Spawn("x", blocking=True, report=Accepts, when=1)


def test_node_itself_cannot_be_built() -> None:
    with pytest.raises(ValidationError, match="abstract"):
        Node(id="plan")


@pytest.mark.parametrize(
    "kwargs",
    [{"report": Accepts}, {"blocking": True}],
    ids=["needs-blocking", "needs-a-report"],
)
def test_spawn_needs_blocking_and_a_report(kwargs: dict[str, Any]) -> None:
    with pytest.raises(TypeError):
        Spawn("x", **kwargs)


def test_spawn_report_must_be_a_fields_subclass() -> None:
    with pytest.raises(ValidationError):
        Spawn("x", blocking=True, report=BaseModel)


def test_next_takes_its_target_positionally() -> None:
    assert Next("x").target == "x"
    assert Next("x").when is None


def test_same_target_on_next_and_spawn() -> None:
    node = Interactive(
        id="plan",
        next=(Next("x"),),
        spawn=(Spawn("x", blocking=True, report=Accepts),),
    )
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


class _Shape(Fields):
    text: str


class _WithHandles(Fields):
    bare: Handle[_Shape]
    optional: Handle[_Shape] | None = None


class _Listed(Fields):
    listed: list[Handle[_Shape]] | None = None


class _Mapped(Fields):
    mapped: dict[str, Handle[_Shape]]


def test_handle_fields_are_a_handle_or_a_union_with_one() -> None:
    assert handle_fields(_WithHandles) == {
        "bare": HandleField(_Shape, many=False),
        "optional": HandleField(_Shape, many=False),
    }


class _Watching(Fields):
    alone: tuple[Handle[_Shape], ...] = ()
    maybe: tuple[Handle[_Shape], ...] | None = None


def test_a_tuple_of_handles_is_a_many_handle_field() -> None:
    assert handle_fields(_Watching) == {
        "alone": HandleField(_Shape, many=True),
        "maybe": HandleField(_Shape, many=True),
    }


@pytest.mark.parametrize("model", [_Listed, _Mapped])
def test_a_handle_inside_a_container_is_refused(model: type[Fields]) -> None:
    with pytest.raises(TypeError, match="inside a container"):
        handle_fields(model)


@pytest.mark.parametrize("slot", ["accepts", "report"])
def test_a_node_refuses_a_handle_inside_a_container(slot: str) -> None:
    with pytest.raises(ValidationError, match="inside a container"):
        Autonomous(id="n", **{slot: _Listed})


@pytest.mark.parametrize("model", [_WithHandles, _Watching], ids=["handle", "tuple"])
def test_a_report_shape_refuses_a_handle(model: type[Fields]) -> None:
    with pytest.raises(ValidationError, match="only a next handover passes one"):
        Autonomous(id="n", report=model)


def test_an_accepts_shape_keeps_its_handles() -> None:
    assert Autonomous(id="n", accepts=_WithHandles).accepts is _WithHandles
