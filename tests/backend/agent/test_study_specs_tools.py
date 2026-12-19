"""The `study_specs` family: settle, drop and check the study's specs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.agent import study_specs_tools
from tests.support.agent import run_context
from tests.support.study import GOOD_SPECS, bundle_doc, settle_all
from tests.support.study_env import study_env, study_settings

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.models import AgentSession, Project, Study, User


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return study_settings()


@pytest.fixture
def env(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
) -> tuple[Session, User, Project, AgentSession, Study, TurnDeps]:
    return study_env(db, tmp_path)


def _fails(body: dict[str, Any]) -> list[str]:
    return [f["code"] for f in body["findings"] if f["level"] == "fail"]


async def test_settle_spec_returns_the_service_shape(env) -> None:
    db, _user, _project, _session, study, deps = env

    result = await study_specs_tools.settle_spec(
        run_context(deps), "question", "How cheap?", "verbatim"
    )

    assert result["stage"] == "scoping"
    assert result["specs"] == {"question": {"value": "How cheap?", "why": "verbatim"}}
    assert result["verdict"]["checker"] == "specs"
    db.expire_all()
    assert set(study.specs) == {"question"}


async def test_settle_spec_refusal_is_an_error_result(env) -> None:
    db, *_rest, study, deps = env

    result = await study_specs_tools.settle_spec(
        run_context(deps), "no_such_key", "x", "because"
    )

    assert "key-unknown" in result["error"]
    db.expire_all()
    assert study.specs == {}


async def test_settle_spec_takes_an_emissions_target_year_mapping(env) -> None:
    db, *_rest, study, deps = env

    result = await study_specs_tools.settle_spec(
        run_context(deps),
        "emissions_target",
        {"2030": 0.45, "2050": 0.0},
        "agreed cap",
    )

    assert "error" not in result
    db.expire_all()
    assert "emissions_target" in study.specs


async def test_drop_spec_removes_a_key_and_refuses_an_unsettled_one(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study, {"question": GOOD_SPECS["question"]})

    dropped = await study_specs_tools.drop_spec(run_context(deps), "question")
    again = await study_specs_tools.drop_spec(run_context(deps), "question")

    assert dropped["specs"] == {}
    assert "not settled" in again["error"]


async def test_check_study_adds_the_fail_lines_of_both_verdicts(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study, {k: v for k, v in GOOD_SPECS.items() if k != "foresight"})
    study.bundle = bundle_doc(
        justified_by={"book": "generation_conversion", "card": "nope", "rung": "L1"}
    )
    db.commit()

    result = await study_specs_tools.check_study(run_context(deps))

    assert result["stage"] == "scoping"
    assert result["passed"] is False
    assert any(line.startswith("[FAIL] key-missing:") for line in result["fix"])
    assert any(
        line.startswith("[FAIL] citation-unresolvable:") for line in result["fix"]
    )
    assert set(result) == {"stage", "specs", "bundle", "passed", "fix"}


async def test_check_study_of_a_clean_study_has_no_fix_lines(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study)

    result = await study_specs_tools.check_study(run_context(deps))

    assert (result["stage"], result["passed"], result["fix"]) == (
        "pre-bundle",
        True,
        [],
    )
    assert result["bundle"] is None
