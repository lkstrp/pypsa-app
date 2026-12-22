"""The `study_bundle` family: write the bundle and submit it."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.agent import study_bundle_tools, study_close_tools
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.results import AgentBundleSubmitResponse
from tests.support.agent import local_exec, run_context, tool_names
from tests.support.agent_services import stub_service
from tests.support.study import add_backend, bundle_doc, settle_all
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


RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
SUCCESS = AgentBundleSubmitResponse(
    run_id=RUN_ID,
    name="bundle-o1",
    status=RunStatus.QUEUED,
    configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
    targets=["results/networks/base_s.nc"],
    monitor_id=MONITOR_ID,
)


def _fails(body: dict[str, Any]) -> list[str]:
    return [f["code"] for f in body["findings"] if f["level"] == "fail"]


async def test_write_bundle_returns_the_verdict_shape(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study)

    result = await study_bundle_tools.write_bundle(
        run_context(deps), Bundle.model_validate(bundle_doc())
    )

    assert result["checker"] == "bundle"
    assert _fails(result) == []
    db.expire_all()
    assert study.bundle["model"] == "alpha"


async def test_write_bundle_returns_a_failing_verdict_not_an_error(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study)
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}

    result = await study_bundle_tools.write_bundle(
        run_context(deps), Bundle.model_validate(bundle_doc(justified_by=cited))
    )

    assert _fails(result) == ["citation-unresolvable"]


async def test_submit_bundle_halts_the_turn_on_the_monitor(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    *_rest, session, _study, deps = env
    submit = stub_service(
        monkeypatch, turn_actions, "submit_session_bundle", returns=SUCCESS
    )

    result = await study_bundle_tools.submit_bundle(run_context(deps))

    assert submit.kwargs == {"backend": None, "require_review": False}
    assert submit.args[2].id == session.id
    assert result == SUCCESS.model_dump(mode="json")
    assert deps.halt == "run bundle-o1"
    # Noted on the turn, so undoing it stops the run.
    assert deps.turn_changes.to_record()["runs"] == [str(RUN_ID)]


@pytest.mark.parametrize(
    ("call", "exec_on", "expected"),
    [
        pytest.param(
            {"backend": "hpc"},
            False,
            {"backend": "hpc", "require_review": False},
            id="named-backend",
        ),
        pytest.param(
            {},
            True,
            {"backend": None, "require_review": True},
            id="exec-on-requires-review",
        ),
    ],
)
async def test_submit_bundle_passes_its_backend_and_review_flag(
    env,
    monkeypatch: pytest.MonkeyPatch,
    call: dict[str, str],
    *,
    exec_on: bool,
    expected: dict[str, object],
) -> None:
    *_rest, deps = env
    if exec_on:
        deps.exec = local_exec()
    submit = stub_service(
        monkeypatch, turn_actions, "submit_session_bundle", returns=SUCCESS
    )

    await study_bundle_tools.submit_bundle(run_context(deps), **call)

    assert submit.kwargs == expected


async def test_submit_bundle_refusal_is_an_error_result_and_does_not_halt(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    *_rest, deps = env
    stub_service(
        monkeypatch,
        turn_actions,
        "submit_session_bundle",
        raises=UnprocessableError("[FAIL] key-missing: 'foresight' is not settled"),
    )

    result = await study_bundle_tools.submit_bundle(run_context(deps))

    assert result == {"error": "[FAIL] key-missing: 'foresight' is not settled"}
    assert deps.halt is None


async def test_submit_bundle_over_a_real_gate_failure_is_the_fail_lines(env) -> None:
    db, *_rest, deps = env
    add_backend(db)

    result = await study_bundle_tools.submit_bundle(run_context(deps))

    assert "bundle-missing" in result["error"]
    assert deps.halt is None


async def test_study_results_offers_submit_and_close_and_the_tools_refuse_early(
    env,
) -> None:
    db, *_rest, deps = env
    add_backend(db)

    names = await tool_names(deps, "study_results")
    submitted = await study_bundle_tools.submit_bundle(run_context(deps))
    closed = await study_close_tools.close_study(run_context(deps), str(uuid.uuid4()))

    assert {"submit_bundle", "close_study"} <= names
    assert "bundle-missing" in submitted["error"]
    assert "error" in closed
    assert deps.halt is None
