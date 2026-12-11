"""Tests for the branch driver over FakeApp and a counting sim."""

from __future__ import annotations

import itertools
import random
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from testbench.client import AppClient, TurnInProgress
from testbench.evals.branch_driver import run_tree
from testbench.evals.interview import Interview
from testbench.evals.sim import SimUser
from tests.fake_app import FakeApp, FakeTurn
from tests.test_interview import _cand, _config

if TYPE_CHECKING:
    import pytest
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo

    from testbench.config import BenchConfig
    from testbench.evals.branching import BranchNode
    from testbench.evals.personas import Persona


def _card(key: str, options: list[str], kind: str = "choice") -> dict[str, Any]:
    return {
        "type": "ask",
        "questions": [
            {
                "id": f"id-{key}",
                "kind": kind,
                "key": key,
                "question": f"Which {key}?",
                "options": [{"value": o, "label": o} for o in options],
            }
        ],
    }


def _asking(key: str, options: list[str], kind: str = "choice") -> FakeTurn:
    return FakeTurn(
        text=f"which {key}?",
        parts=[{"type": "text", "text": f"which {key}?"}, _card(key, options, kind)],
    )


def _counting_sim(config: BenchConfig) -> SimUser:
    counter = itertools.count(1)

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content=f"reply {next(counter)}")])

    return SimUser(config, model=FunctionModel(function))


def _trunk(
    fake: FakeApp, persona: Persona, config: BenchConfig
) -> tuple[Interview, UUID]:
    session_id = uuid4()
    fake.queue_session_id(session_id)
    interview = Interview(
        persona,
        AppClient(config, transport=fake.transport),
        _counting_sim(config),
        config,
        batch="batch",
        rng=random.Random(0),
        until="results",
        log=lambda _msg: None,
    )
    return interview, session_id


def _queue_ids(fake: FakeApp, n: int) -> list[UUID]:
    ids = [uuid4() for _ in range(n)]
    for session_id in ids:
        fake.queue_session_id(session_id)
    return ids


def _persona(branches: list[dict[str, Any]], budget: int) -> Persona:
    return _cand(branches=branches, branch_budget=budget)


def _children(node: BranchNode) -> list[tuple[str, str, str]]:
    return [(c.point, c.answer, c.state) for c in node.children]


async def test_two_points_with_a_budget_of_three_give_three_leaves() -> None:
    fake = FakeApp()
    config = _config(max_turns=3)
    persona = _persona(
        [
            {"point": "ask:scope", "answers": "all"},
            {"point": "ask:mode", "answers": ["a", "b"]},
        ],
        3,
    )
    trunk, trunk_session = _trunk(fake, persona, config)
    eu, de, eu_a, eu_b = _queue_ids(fake, 4)
    fake.script(trunk_session, [_asking("scope", ["eu", "de"])])
    fake.script(eu, [_asking("mode", ["a", "b"])])
    fake.script(de, [_asking("mode", ["a", "b"]), FakeTurn(text="done de")])
    fake.script(eu_a, [FakeTurn(text="done eu a")])
    fake.script(eu_b, [FakeTurn(text="done eu b")])

    run = await run_tree(trunk, persona, 3)

    names = [interview.name for interview, _ in run.leaves]
    assert names == [
        f"{trunk.name}+eu+a",
        f"{trunk.name}+eu+b",
        f"{trunk.name}+de+a",
    ]
    paths = [[s.answer.id for s in o.branch_path] for _, o in run.leaves]
    assert paths == [["eu", "a"], ["eu", "b"], ["de", "a"]]
    assert [o.name for _, o in run.leaves] == names
    # The trunk's prefix was posted once; the leaves posted only their own turns.
    assert [content for content, _ in fake.posted[trunk_session]] == ["reply 1"]
    assert fake.posted[eu_a][-1][1] == [{"question_id": "id-mode", "values": ["a"]}]
    assert fake.posted[de][-1][1] == [{"question_id": "id-mode", "values": ["a"]}]
    assert [source for source, _, _ in fake.forks] == [
        trunk_session,
        trunk_session,
        eu,
        eu,
    ]
    assert run.tree.children[0].children[0].name == f"{trunk.name}+eu+a"
    assert _children(run.tree) == [
        ("ask:scope", "eu", "leaf"),
        ("ask:scope", "de", "leaf"),
    ]
    assert _children(run.tree.children[1]) == [("ask:mode", "a", "leaf")]
    assert run.tree.children[1].children[0].name == f"{trunk.name}+de+a"


async def test_a_fork_that_hits_a_live_turn_gives_an_infra_leaf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeApp()
    config = _config(max_turns=2)
    persona = _persona([{"point": "ask:scope", "answers": ["eu", "de"]}], 2)
    trunk, trunk_session = _trunk(fake, persona, config)
    (de,) = _queue_ids(fake, 1)
    fake.script(trunk_session, [_asking("scope", ["eu", "de"])])
    fake.script(de, [FakeTurn(text="done")])
    real = trunk.client.fork_session
    calls: list[int] = []

    async def flaky(session_id: UUID, message_id: UUID) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 1:
            raise TurnInProgress(409, "A turn is already in progress")
        return await real(session_id, message_id)

    monkeypatch.setattr(trunk.client, "fork_session", flaky)

    run = await run_tree(trunk, persona, 2)

    (eu_leaf, eu_outcome), (de_leaf, de_outcome) = run.leaves
    assert eu_leaf.name == f"{trunk.name}+eu"
    assert eu_outcome.status == "infra"
    assert eu_outcome.session_id is None
    assert "409" in (eu_outcome.error or "")
    assert [s.answer.id for s in eu_outcome.branch_path] == ["eu"]
    assert de_leaf.name == f"{trunk.name}+de"
    assert de_outcome.status == "max-turns"
    assert (run.tree.children[0].state, run.tree.children[0].reason) == (
        "infra",
        eu_outcome.error,
    )


async def test_a_point_never_reached_gives_an_infra_leaf() -> None:
    fake = FakeApp()
    config = _config(max_turns=2)
    persona = _persona(
        [
            {"point": "closure", "answers": ["satisfied"]},
            {"point": "ask:scope", "answers": ["eu"]},
        ],
        2,
    )
    trunk, trunk_session = _trunk(fake, persona, config)
    (eu,) = _queue_ids(fake, 1)
    fake.script(trunk_session, [_asking("scope", ["eu", "de"])])
    fake.script(eu, [FakeTurn(text="done")])

    run = await run_tree(trunk, persona, 2)

    ((_, outcome),) = run.leaves
    assert outcome.status == "infra"
    assert outcome.error == "decision point closure never reached (run ended max-turns)"
    assert [s.answer.id for s in outcome.branch_path] == ["eu"]
    assert run.tree.children[0].state == "infra"


async def test_a_trunk_that_never_reaches_a_point_is_one_infra_leaf() -> None:
    fake = FakeApp()
    config = _config(max_turns=1)
    persona = _persona([{"point": "ask:scope", "answers": "all"}], 2)
    trunk, trunk_session = _trunk(fake, persona, config)
    fake.script(trunk_session, [FakeTurn(text="no card")])

    run = await run_tree(trunk, persona, 2)

    ((interview, outcome),) = run.leaves
    assert interview is trunk
    assert outcome.status == "infra"
    assert outcome.branch_path == []
    assert "decision point ask:scope never reached" in (outcome.error or "")
    assert run.tree.state == "infra"
    assert run.tree.children == []


async def test_all_on_a_non_choice_card_gives_an_infra_leaf() -> None:
    fake = FakeApp()
    config = _config(max_turns=2)
    persona = _persona([{"point": "ask:scope", "answers": "all"}], 2)
    trunk, trunk_session = _trunk(fake, persona, config)
    fake.script(trunk_session, [_asking("scope", [], kind="text")])

    run = await run_tree(trunk, persona, 2)

    ((_, outcome),) = run.leaves
    assert outcome.status == "infra"
    assert "ask:scope" in (outcome.error or "")
    assert "choice" in (outcome.error or "")
    assert fake.forks == []


async def test_a_budget_cut_gives_a_cut_node_and_no_leaf() -> None:
    fake = FakeApp()
    config = _config(max_turns=2)
    persona = _persona([{"point": "ask:scope", "answers": "all"}], 1)
    trunk, trunk_session = _trunk(fake, persona, config)
    (eu,) = _queue_ids(fake, 1)
    fake.script(trunk_session, [_asking("scope", ["eu", "de"])])
    fake.script(eu, [FakeTurn(text="done")])

    run = await run_tree(trunk, persona, 1)

    assert [interview.name for interview, _ in run.leaves] == [f"{trunk.name}+eu"]
    assert _children(run.tree) == [
        ("ask:scope", "eu", "leaf"),
        ("ask:scope", "de", "cut"),
    ]
    assert run.tree.children[1].name is None
    assert run.tree.children[1].reason
    assert len(fake.forks) == 1
