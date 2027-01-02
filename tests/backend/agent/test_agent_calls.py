"""`calls`: the agent's service calls over the turn's own `Access`, and the error
policy that keeps a refusal out of the model's way."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallFailure, CallRefusal
from pypsa_app.backend.errors import DomainError, ErrorCode, UnavailableError
from pypsa_app.backend.models import ProjectRole, User, UserRole, UserStatus
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.services.assistant import document_actions, turn_actions
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from recordstats import ComponentNotFoundError
from tests.support.agent import deps_for
from tests.support.agent_monitors import add_session
from tests.support.agent_services import stub_service
from tests.support.settings import settings_override
from tests.support.users import add_member, add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


class _CodedError(DomainError):
    status_code = 409
    code = ErrorCode.DOCUMENT_CONFLICT


class _Body(BaseModel):
    value: int


def _raising(error: Exception) -> Any:
    def fn(_db: Session, _access: Access) -> None:
        raise error

    return fn


async def test_a_refusal_carries_status_code_detail_and_body(
    engine_db: Session,
) -> None:
    deps = deps_for(engine_db)

    with pytest.raises(CallRefusal) as refused:
        await calls.call(deps, _raising(_CodedError("stale")), action="probe")

    assert refused.value.status == 409
    assert refused.value.code == ErrorCode.DOCUMENT_CONFLICT
    assert refused.value.detail == "stale"
    assert refused.value.body == {"detail": "stale", "code": "document_conflict"}


async def test_a_refusal_comes_back_as_an_error_result_never_raised(
    engine_db: Session,
) -> None:
    deps = deps_for(engine_db)

    out = await calls.result(
        deps, calls.call(deps, _raising(_CodedError("stale")), action="p")
    )

    assert out == {"error": "stale"}


async def test_a_domain_error_of_500_is_a_failure(engine_db: Session) -> None:
    deps = deps_for(engine_db)
    broken = UnavailableError("backend is down")

    with pytest.raises(CallFailure, match="probe failed: backend is down"):
        await calls.call(deps, _raising(broken), action="probe")

    out = await calls.result(deps, calls.call(deps, _raising(broken), action="probe"))
    assert out == {"error": "probe failed: backend is down"}


async def test_an_unexpected_exception_is_a_failure(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    deps = deps_for(engine_db)

    broken = RuntimeError("INSERT-PARAMS-4be1")

    with caplog.at_level(logging.ERROR), pytest.raises(CallFailure) as failed:
        await calls.call(deps, _raising(broken), action="probe")

    assert str(failed.value) == "probe failed: internal error"
    out = await calls.result(deps, calls.call(deps, _raising(broken), action="probe"))
    assert out == {"error": "probe failed: internal error"}
    assert "Agent call failed" in caplog.text
    assert "INSERT-PARAMS-4be1" in caplog.text


def _invalid(_db: Session, _access: Access) -> _Body:
    return _Body(value="x")


@pytest.mark.parametrize(
    ("fn", "status", "detail"),
    [
        pytest.param(
            _raising(ComponentNotFoundError("no such bus")),
            404,
            "no such bus",
            id="record-read-error",
        ),
        pytest.param(_invalid, 422, "", id="invalid-model-argument"),
    ],
)
async def test_a_service_error_is_a_refusal_with_its_status(
    engine_db: Session, fn: Any, status: int, detail: str
) -> None:
    deps = deps_for(engine_db)

    with pytest.raises(CallRefusal) as refused:
        await calls.call(deps, fn, action="probe")

    assert refused.value.status == status
    assert detail in refused.value.detail


def test_uuid_arg_refuses_a_bad_id() -> None:
    wanted = uuid.uuid4()
    assert calls.uuid_arg(str(wanted), "run_id") == wanted
    with pytest.raises(CallRefusal) as refused:
        calls.uuid_arg("nope", "run_id")
    assert refused.value.status == 422
    assert "run_id" in refused.value.detail


async def test_call_hands_the_function_a_session_the_turns_access_and_its_session(
    engine_db: Session,
) -> None:
    deps = deps_for(engine_db)
    seen: list[tuple[Session, Access]] = []

    out = await calls.call(
        deps, lambda db, access: seen.append((db, access)) or _Body(value=1), action="p"
    )

    assert out == _Body(value=1)
    ((db, access),) = seen
    assert db is not engine_db
    assert access.project.id == deps.project_id
    assert access.role == ProjectRole.OWNER

    loaded = await calls.call(
        deps, lambda db, _access: calls.session_of(db, deps).id, action="p"
    )
    assert loaded == deps.session_id


async def test_acall_runs_an_async_service_on_the_loop(engine_db: Session) -> None:
    deps = deps_for(engine_db)

    async def service(_db: Session, access: Access) -> _Body:
        return _Body(value=access.project.id.int % 7)

    out = await calls.acall(deps, service, action="probe")

    assert out == _Body(value=deps.project_id.int % 7)

    async def refuse(_db: Session, _access: Access) -> None:
        raise _CodedError("no")

    with pytest.raises(CallRefusal) as refused:
        await calls.acall(deps, refuse, action="probe")
    assert refused.value.status == 409


async def test_a_viewers_write_is_refused_while_a_read_succeeds(
    engine_db: Session,
) -> None:
    owner = add_user(engine_db)
    project = add_project(engine_db, owner)
    viewer = add_user(engine_db)
    add_member(engine_db, project, viewer, ProjectRole.VIEWER)
    session = add_session(engine_db, viewer, project)
    deps = deps_for(engine_db, user=viewer, project_row=project, session=session)

    listed = await calls.call(
        deps,
        lambda db, access: document_actions.list_documents_action(db, access, "report"),
        action="list_documents",
        write=False,
    )
    assert listed is not None
    with pytest.raises(CallRefusal) as refused:
        await calls.call(
            deps,
            lambda db, access: turn_actions.arm_session_monitor(
                db,
                access,
                calls.session_of(db, deps),
                subject_id=uuid.uuid4(),
                timeout=None,
            ),
            action="monitor",
        )
    assert refused.value.status == 403


async def test_a_user_disabled_between_two_calls_has_the_second_refused(
    engine_db: Session,
) -> None:
    deps = deps_for(engine_db)
    assert await calls.call(
        deps, lambda _db, _access: _Body(value=1), action="p", write=False
    )

    user = engine_db.get(User, deps.user_id)
    assert user is not None
    user.status = UserStatus.DISABLED
    engine_db.commit()

    with pytest.raises(CallRefusal) as refused:
        await calls.call(deps, lambda _db, _access: _Body(value=2), action="p")
    assert refused.value.status == 403
    assert refused.value.detail == "Your account is disabled"


async def test_an_admin_override_audits_each_call_on_a_closed_project(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, add_user(engine_db))
    session = add_session(engine_db, admin, project)
    deps = deps_for(engine_db, user=admin, project_row=project, session=session)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        await calls.call(
            deps, lambda _db, _access: _Body(value=1), action="read", write=False
        )
        (read,) = [r for r in caplog.records if r.name == AUDIT_LOGGER]
        await calls.call(
            deps, lambda _db, _access: _Body(value=1), action="save_report"
        )

    written = [r for r in caplog.records if r.name == AUDIT_LOGGER]
    assert len(written) == 2
    assert read.getMessage() == "admin.override"
    assert read.action == "read"
    assert written[1].action == "save_report"


async def test_an_admin_read_of_an_instance_visible_project_is_not_audited(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    settings_override(mode="server", auth={"sharing_instance_visible_enabled": True})
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, add_user(engine_db), instance_visible=True)
    session = add_session(engine_db, admin, project)
    deps = deps_for(engine_db, user=admin, project_row=project, session=session)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        await calls.call(
            deps, lambda _db, _access: _Body(value=1), action="read", write=False
        )

    assert not [r for r in caplog.records if r.name == AUDIT_LOGGER]


# workflow_not_ready


def _status(monkeypatch: pytest.MonkeyPatch, **fields: Any) -> None:
    async def fake(_project: Any) -> WorkflowStatusResponse:
        return WorkflowStatusResponse(**fields)

    monkeypatch.setattr(calls, "workflow_status", fake)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            {"status": "failed", "error": "bucket said no"},
            "workflow source fill failed: bucket said no",
        ),
        ({"status": "ready"}, "workflow source just landed, retry the call"),
        ({"status": "absent", "error": "No source here."}, "No source here."),
    ],
)
async def test_workflow_not_ready_reads_the_status_in_process(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, Any],
    message: str,
) -> None:
    deps = deps_for(engine_db)
    _status(monkeypatch, **fields)

    assert await calls.workflow_not_ready(deps) == {"error": message}
    assert deps.halt is None


@pytest.mark.parametrize("state", ["unfilled", "filled"])
async def test_workflow_not_ready_names_the_fill_for_a_template_bound_project(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    deps = deps_for(
        engine_db,
        project=ProjectDirInfo(project_id="p1", workdir="/x", source_state=state),
    )
    _status(monkeypatch, status="unfilled")

    out = await calls.workflow_not_ready(deps)

    assert "clone" not in out["error"]
    assert "read or change a workflow file" in out["error"]


async def test_workflow_not_ready_tells_how_a_template_fill_stands(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = deps_for(
        engine_db,
        project=ProjectDirInfo(project_id="p1", workdir="/x", source_state="unfilled"),
    )

    _status(monkeypatch, status="failed", error="bucket down")
    failed = await calls.workflow_not_ready(deps)
    _status(monkeypatch, status="ready")
    ready = await calls.workflow_not_ready(deps)

    assert failed == {"error": "workflow source fill failed: bucket down"}
    assert ready == {"error": "workflow source just landed, retry the call"}


async def test_a_not_ready_refusal_becomes_the_not_ready_result(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = deps_for(engine_db)
    _status(monkeypatch, status="absent", error="No source here.")

    class _NotReadyError(DomainError):
        status_code = 409
        code = ErrorCode.WORKFLOW_NOT_READY

    out = await calls.result(
        deps, calls.call(deps, _raising(_NotReadyError("no checkout")), action="p")
    )

    assert out == {"error": "No source here."}


async def test_a_failed_status_read_is_reported_not_raised(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = deps_for(engine_db)

    for error, said in (
        (_CodedError("db gone"), "db gone"),
        (UnavailableError("db gone"), "workflow_status failed: db gone"),
    ):
        stub_service(monkeypatch, calls, "workflow_status", raises=error)
        assert await calls.workflow_not_ready(deps) == {
            "error": f"Could not read the workflow status: {said}"
        }
    assert deps.halt is None
