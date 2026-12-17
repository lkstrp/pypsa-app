"""The pin set resolution and the trial key."""

from __future__ import annotations

import pytest

from console.config import ConsoleConfig
from console.evals.branching import BranchStep
from console.evals.personas import BranchAnswer, load_personas
from console.evals.pins import (
    UNKNOWN,
    Pins,
    Target,
    commit_from_version,
    resolve_pins,
    target_pins,
    trial_key,
)

_PINS = Pins(
    app_commit="abc",
    assistant_model="a-model",
    sim_model="s-model",
    judge_model="j-model",
    console_version="v1",
)


def test_key_is_stable() -> None:
    persona = load_personas()[0]
    assert trial_key(persona, _PINS, 0) == trial_key(persona.model_copy(), _PINS, 0)


@pytest.mark.parametrize("field", list(Pins.model_fields))
def test_key_changes_with_each_pin(field: str) -> None:
    persona = load_personas()[0]
    other = _PINS.model_copy(update={field: "changed"})
    assert trial_key(persona, other, 0) != trial_key(persona, _PINS, 0)


def test_key_changes_with_index_and_persona() -> None:
    first, second = load_personas()[:2]
    assert trial_key(first, _PINS, 0) != trial_key(first, _PINS, 1)
    assert trial_key(first, _PINS, 0) != trial_key(second, _PINS, 0)


def test_commit_from_version() -> None:
    assert commit_from_version("1.2.3.dev4+g1a2b3c4.d20260101") == "1a2b3c4"
    assert commit_from_version("1.2.3") == "1.2.3"
    assert commit_from_version(None) is None


def _config(**over: object) -> ConsoleConfig:
    return ConsoleConfig(
        sim_model="sim", judge_model=None, assistant_model=None, **over
    )  # type: ignore[arg-type]


_VERSION = {"version": "1.0+gdead", "agent_models": ["m0", "m1"]}


def test_target_pins_follow_the_version_body_and_config() -> None:
    assert target_pins(_VERSION, _config()) == Target(
        app_commit="dead", assistant_model="m0", sim_model="sim", judge_model="sim"
    )
    cfg = _config().model_copy(update={"assistant_model": "m1", "judge_model": "j"})
    target = target_pins(_VERSION, cfg)
    assert (target.assistant_model, target.judge_model) == ("m1", "j")


def test_target_pins_leave_an_unreported_part_none() -> None:
    target = target_pins({}, _config())
    assert target.app_commit is None
    assert target.assistant_model is None
    assert target.sim_model == "sim"


def test_target_pins_resolve_the_sim_through_the_assistant_provider() -> None:
    cfg = ConsoleConfig(assistant_base_url="http://llm/v1", assistant_models="gpt-x")
    target = target_pins({}, cfg)
    assert (target.sim_model, target.judge_model) == ("gpt-x", "gpt-x")


def test_resolve_pins_is_the_target_with_unknown_for_gaps() -> None:
    pins = resolve_pins(_VERSION, _config())
    assert (pins.app_commit, pins.assistant_model) == ("dead", "m0")
    assert (pins.sim_model, pins.judge_model) == ("sim", "sim")
    assert pins.console_version
    empty = resolve_pins({}, _config())
    assert (empty.app_commit, empty.assistant_model) == (UNKNOWN, UNKNOWN)


def test_a_branch_path_changes_the_key_and_an_empty_one_does_not() -> None:
    persona = load_personas()[0]
    step = BranchStep(
        point="plan", answer=BranchAnswer(value="confirm", id="confirm", expect=None)
    )
    assert trial_key(persona, _PINS, 0, ()) == trial_key(persona, _PINS, 0)
    assert trial_key(persona, _PINS, 0, [step]) != trial_key(persona, _PINS, 0)
