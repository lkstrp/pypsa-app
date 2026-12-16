"""Tests for the pure branch path logic, on fixed personas."""

from __future__ import annotations

import pytest

from testbench.evals.branching import (
    BranchNode,
    BranchStep,
    case_name,
    leaf_expect,
    leaf_name,
    parse_point,
    path_id,
    resolve_answers,
    split_budget,
)
from testbench.evals.personas import (
    Branch,
    BranchAnswer,
    Expect,
    Persona,
)


def _study(**overrides: object) -> Persona:
    defaults: dict[str, object] = {
        "kind": "study",
        "topic": "capacity-expansion",
        "country": "FR",
        "situation": "situation",
        "opener": "opener",
        "hidden_details": ["detail"],
    }
    defaults.update(overrides)
    return Persona.model_validate(defaults)


def test_parse_point() -> None:
    assert parse_point("ask:horizon") == ("ask", "horizon")
    assert parse_point("plan") == ("plan", None)
    assert parse_point("closure") == ("closure", None)
    for bad in ("ask:", "ask", "plan:x", "finish", ""):
        with pytest.raises(ValueError, match="point"):
            parse_point(bad)


def test_resolve_all_on_ask_uses_option_values() -> None:
    branch = Branch(point="ask:horizon", answers="all")
    got = resolve_answers(branch, ["2030", "2040 target"])
    assert [(a.value, a.id) for a in got] == [
        ("2030", "2030"),
        ("2040 target", "2040-target"),
    ]


def test_resolve_all_on_closure() -> None:
    branch = Branch(point="closure", answers="all")
    plain = resolve_answers(branch, [])
    assert [a.value for a in plain] == [
        "satisfied",
        "explore",
        "rerun-replace",
        "rerun-compare",
    ]
    scripted = resolve_answers(branch, [], followup=True)
    assert scripted[-1].value == "scripted"


def test_resolve_explicit_keeps_declared_answers() -> None:
    branch = Branch(point="plan", answers=["confirm", "use hourly resolution"])
    got = resolve_answers(branch, [])
    assert [a.id for a in got] == ["confirm", "use-hourly-resolution"]


def test_split_budget_gives_remainder_to_first() -> None:
    assert split_budget(7, 3) == [3, 2, 2]
    assert split_budget(2, 3) == [1, 1, 0]
    assert split_budget(1, 1) == [1]


def test_names() -> None:
    path = [
        BranchStep(point="ask:h", answer=BranchAnswer(value="a", id="a")),
        BranchStep(point="plan", answer=BranchAnswer(value="confirm", id="confirm")),
    ]
    assert path_id(path) == "a+confirm"
    assert leaf_name("b-x-fr", path) == "b-x-fr+a+confirm"
    assert case_name("x", path) == "x+a+confirm"
    assert leaf_name("b-x-fr", []) == "b-x-fr"
    assert case_name("x", []) == "x"


def test_leaf_expect_merges_field_by_field() -> None:
    persona = _study(
        expect={"stage": "bundle", "report": True},
        branches=[
            {
                "point": "plan",
                "answers": [
                    {"value": "confirm", "expect": {"stage": "run"}},
                    "cheaper",
                ],
            },
            {"point": "closure", "answers": [{"value": "satisfied", "expect": {}}]},
        ],
        branch_budget=2,
    )
    plan, closure = persona.branches
    a0, a1 = resolve_answers(plan, [])
    (c0,) = resolve_answers(closure, [])
    run = leaf_expect(persona, [BranchStep(point="plan", answer=a0)])
    assert run == Expect(stage="run", report=True)
    same = leaf_expect(persona, [BranchStep(point="plan", answer=a1)])
    assert same == persona.expect
    both = leaf_expect(
        persona,
        [
            BranchStep(point="plan", answer=a0),
            BranchStep(point="closure", answer=c0),
        ],
    )
    assert both.stage == "run"
    assert leaf_expect(persona, []) == persona.expect


def test_branch_node_tree() -> None:
    node = BranchNode(
        point="plan",
        answer="confirm",
        state="leaf",
        name="b-x-fr+confirm",
    )
    assert node.children == []
    parent = BranchNode(point="ask:h", answer="a", state="cut", children=[node])
    assert parent.name is None
    assert parent.children[0] is node
