"""Session state survives serialisation, and the store hands back what it was given."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from contextgraph import (
    Branch,
    InMemoryStore,
    Outcome,
    Received,
    Report,
    SessionState,
    Step,
    StepStatus,
    Via,
    WaitFor,
)


def _state() -> SessionState:
    received = Received(via=Via.START, fields={"a": [1, {"b": None}]}, note="hi")
    report = Report(
        branch_id="b1", outcome=Outcome.DONE, fields={"x": 1}, note=None, step_id="s2"
    )
    return SessionState(
        session_id="sess",
        branches={
            "main": Branch(
                id="main",
                parent_id=None,
                spawning_step_id=None,
                holder_id=None,
                blocking=True,
                step_ids=("s1",),
                report=None,
            ),
            "b1": Branch(
                id="b1",
                parent_id="main",
                spawning_step_id="s1",
                holder_id="s1",
                blocking=False,
                step_ids=("s2",),
                report=report,
            ),
        },
        steps={
            "s1": Step(
                id="s1",
                branch_id="main",
                node_id="intake",
                status=StepStatus.WAITING,
                wait=WaitFor.BRANCH,
                received=received,
                events=(["e"],),
                reports=(report,),
                values={"k": {"n": [1, None]}},
            ),
        },
        branch_counter=1,
        step_counter=2,
    )


def test_state_round_trips_through_json_and_stays_equal() -> None:
    state = _state()
    assert SessionState.model_validate_json(state.model_dump_json()) == state


def test_store_returns_what_was_saved() -> None:
    store = InMemoryStore()
    state = _state()
    store.create(state)
    updated = state.model_copy(update={"step_counter": 5})
    store.update("sess", lambda _: (updated, None))
    assert store.load("sess") == updated


def test_store_refuses_to_create_an_existing_session() -> None:
    store = InMemoryStore()
    store.create(_state())
    with pytest.raises(ValueError, match="sess"):
        store.create(_state())


def test_branch_and_step_ids_are_separate_sequences() -> None:
    state = SessionState(session_id="x", branches={}, steps={})
    ids = []
    for kind in ("branch", "step", "branch", "step", "step"):
        if kind == "branch":
            new_id, state = state.issue_branch_id()
        else:
            new_id, state = state.issue_step_id()
        ids.append(new_id)
        if kind == "branch" and new_id == "main":
            state = state.model_copy(
                update={
                    "branches": {
                        "main": Branch(
                            id="main",
                            parent_id=None,
                            spawning_step_id=None,
                            holder_id=None,
                            blocking=True,
                            step_ids=(),
                            report=None,
                        )
                    }
                }
            )
    assert ids == ["main", "s1", "b1", "s2", "s3"]


def test_unknown_session_raises_key_error() -> None:
    store = InMemoryStore()
    with pytest.raises(KeyError):
        store.load("nope")
    with pytest.raises(KeyError):
        store.update("sess", lambda s: (s, None))


def test_unknown_fields_are_refused() -> None:
    payload = _state().model_dump(mode="json")
    payload["surprise"] = 1
    with pytest.raises(ValidationError):
        SessionState.model_validate_json(json.dumps(payload))
