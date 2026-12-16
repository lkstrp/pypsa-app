"""Helpers for the contextgraph engine tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from contextgraph import Refused

if TYPE_CHECKING:
    from contextgraph import Refusal, Session


def refusal_of(call, *args, **kwargs) -> Refusal:
    """Call `call`, expect it to be refused, and return the reason."""
    with pytest.raises(Refused) as caught:
        call(*args, **kwargs)
    return caught.value.refusal


def at_plan(session: Session) -> str:
    """Move the session to a `plan` step on the main branch."""
    session.write("s1", "study_type", "capacity")
    return session.take_next("s1", "plan", {"study_type": "capacity"})


def lookup(session: Session, from_step: str) -> tuple[str, str]:
    """Spawn a lookup, and return its branch id and first step id."""
    branch_id = session.spawn(from_step, "lookup", {"query": "q"})
    return branch_id, session.branch(branch_id).step_ids[0]


def run_branch(session: Session) -> tuple[str, str, str]:
    """Move to `plan`, spawn `run`, and return the plan step, run branch, run step."""
    at = at_plan(session)
    branch_id = session.spawn(at, "run")
    return at, branch_id, session.branch(branch_id).step_ids[0]
