"""Every service that takes an ``Access`` states its role gate, and a census proves it.

A walk over ``pypsa_app.backend.services`` collects each public function with an
``Access`` parameter and refuses one that is in neither table below: ``GATED``
(a write, with the least role it needs) or ``READS`` (touches nothing a viewer may
not). A sqlite write tracer and a workdir snapshot then check the tables against
behaviour. A call below a gated service's role (a viewer's, or a non-member's for a
viewer-gated one) is refused with the role sentence before any statement or file
write, and the call at the minimum role gets past the gate. A viewer's call to a
read leaves no trace at all.

The route half asserts the dependencies answer "may see" only (no ``minimum``)
and that the 403 and 404 a route gives come from the service and the ladder.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Self

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import event

import pypsa_app.backend.services as services_pkg
from pypsa_app.backend.api import deps
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.project_documents import router as documents_router
from pypsa_app.backend.api.routes.project_members import router as members_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.errors import DomainError, ForbiddenError
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Document,
    Project,
    ProjectRole,
    Run,
    User,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import AgentSessionCreate
from pypsa_app.backend.schemas.boards import AddEntry, PlaceDefinition
from pypsa_app.backend.schemas.documents import ReportBody
from pypsa_app.backend.schemas.project import ProjectUpdate
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.services.access.policy import Access, effective_role
from pypsa_app.backend.services.assistant import (
    chart_readback,
    document_actions,
    monitors,
    stage,
    turn_actions,
    turn_changes,
    turn_open,
    turn_undo,
    versions,
    walk,
)
from pypsa_app.backend.services.assistant import files as agent_files
from pypsa_app.backend.services.assistant import fork as agent_fork
from pypsa_app.backend.services.assistant.backends import add_backend
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.run_view import get_project_run
from pypsa_app.backend.services.assistant.session import create_session
from pypsa_app.backend.services.boards import service as boards_service
from pypsa_app.backend.services.boards.address import (
    locate,
    point_at,
    resolve_address,
)
from pypsa_app.backend.services.boards.kinds import open_compare
from pypsa_app.backend.services.boards.placed import check_placed
from pypsa_app.backend.services.documents import citations
from pypsa_app.backend.services.documents import reports as document_reports
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents.chat_uses import chat_uses
from pypsa_app.backend.services.katalog import attach as katalog_attach
from pypsa_app.backend.services.katalog.attached import list_runs
from pypsa_app.backend.services.metering.ledger import run_cost
from pypsa_app.backend.services.networks import ingest, records
from pypsa_app.backend.services.pointers.adjust import adjust_chart
from pypsa_app.backend.services.pointers.resolve import resolve_chart
from pypsa_app.backend.services.pointers.uses import uses_of
from pypsa_app.backend.services.projects import delete, members, workdir
from pypsa_app.backend.services.projects import project as project_service
from pypsa_app.backend.services.projects.source import prepare_source
from pypsa_app.backend.services.runs import control, dispatch
from pypsa_app.backend.services.runs.dispatch import RunCreateParams
from pypsa_app.backend.services.runs.queries import load_run, run_response, run_summary
from pypsa_app.backend.services.study import edit as study_edit
from pypsa_app.backend.services.study import leftovers
from pypsa_app.backend.services.study.change_run import prepare_change_run
from pypsa_app.backend.services.study.close import close_study_for_run
from pypsa_app.backend.services.study.review import fold_for_review
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.workdir.paths import ensure_app_dir, project_dir
from tests.support.agent import mint_turn
from tests.support.agent_monitors import add_run
from tests.support.documents import compare_body
from tests.support.study import bundle_doc
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentResponse

OWNER, EDITOR, VIEWER = ProjectRole.OWNER, ProjectRole.EDITOR, ProjectRole.VIEWER
WRITE_VERBS = {"INSERT", "UPDATE", "DELETE"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (projects_router, "/projects"),
        (members_router, "/projects"),
        (documents_router, "/projects"),
        (runs_router, "/runs"),
        (agent_router, "/agent"),
    )


def _access(db: Session, project: Project, user: User) -> Access:
    db.refresh(project)
    return effective_role(user, project, instance_visible_enabled=False)


class Setup:
    """A project with an owner, a viewer, an editor, a session and a document."""

    def __init__(self, db: Session) -> None:
        self.db = db
        owner = add_user(db)
        self.project = add_project(db, owner)
        viewer = add_user(db)
        editor = add_user(db)
        add_member(db, self.project, viewer, ProjectRole.VIEWER)
        add_member(db, self.project, editor, ProjectRole.EDITOR)
        ensure_app_dir(self.project)
        self.viewer = _access(db, self.project, viewer)
        self.editor = _access(db, self.project, editor)
        self.owner = _access(db, self.project, owner)
        self.outsider = _access(db, self.project, add_user(db))
        self.session = mint_turn(db, owner, self.project)
        created = documents.create(db, self.owner, "report", "D", None)
        self.document_id = created.id
        self.document_slug = created.slug
        backend = ComputeBackendRow(name=f"stored-{_id().hex[:8]}", type="slurm-ssh")
        db.add(backend)
        db.flush()
        stored = add_run(db, project=self.project)
        stored.backend_id = backend.id
        db.commit()
        self.stored_run_id = stored.id

    def run(self) -> Run:
        """A run that exists only in memory, for the writes that refuse first."""
        return Run(id=uuid.uuid4(), project_id=self.project.id, workflow="wf")

    def stored_run(self) -> Run:
        run = load_run(self.db, self.stored_run_id)
        assert run is not None
        return run


def _remote_backend() -> ComputeBackendRow:
    return ComputeBackendRow(name="remote", type="slurm-ssh")


Call = Callable[[Setup, Access], Any]


def _id() -> uuid.UUID:
    return uuid.uuid4()


def _bundle() -> Bundle:
    return Bundle.model_validate(bundle_doc())


# name -> (call, least role). Keys are "module.function".
GATED: dict[str, tuple[Call, ProjectRole]] = {
    "members.add_member": (
        lambda s, a: members.add_member(
            s.db, a, user_id=_id(), role=ProjectRole.VIEWER
        ),
        OWNER,
    ),
    "members.change_role": (
        lambda s, a: members.change_role(
            s.db, a, user_id=_id(), role=ProjectRole.VIEWER
        ),
        OWNER,
    ),
    "members.remove_member": (
        lambda s, a: members.remove_member(s.db, a, user_id=_id()),
        OWNER,
    ),
    "members.lookup_user": (lambda s, a: members.lookup_user(s.db, a, "x"), OWNER),
    "project.update_project": (
        lambda s, a: project_service.update_project(
            s.db, a, ProjectUpdate(name="renamed")
        ),
        OWNER,
    ),
    "delete.delete_project": (
        lambda s, a: delete.delete_project(s.db, a),
        OWNER,
    ),
    "ingest.stage_upload_file": (
        lambda s, a: ingest.stage_upload_file(s.db, a, "a.nc", iter([b"x"])),
        EDITOR,
    ),
    "records.delete_network": (
        lambda _s, a: records.delete_network(a, "n.record"),
        EDITOR,
    ),
    "attach.attach_run": (
        lambda s, a: katalog_attach.attach_run(s.db, a, "alpha"),
        EDITOR,
    ),
    "workdir.upload_workdir_file": (
        lambda s, a: workdir.upload_workdir_file(s.db, a, "a.txt", iter([b"x"])),
        EDITOR,
    ),
    "workdir.write_workdir_file": (
        lambda s, a: workdir.write_workdir_file(s.db, a, "a.txt", "x"),
        EDITOR,
    ),
    "document_actions.create_report_action": (
        lambda s, a: document_actions.create_report_action(s.db, a, "R4", _id()),
        EDITOR,
    ),
    "document_actions.save_document_action": (
        lambda s, a: document_actions.save_document_action(
            s.db,
            a,
            f"report:{s.document_id}",
            None,
            version=1,
            body={"markdown": "x"},
            message_id=_id(),
        ),
        EDITOR,
    ),
    "document_actions.edit_report_action": (
        lambda s, a: document_actions.edit_report_action(
            s.db, a, "d", None, "", "x", _id()
        ),
        EDITOR,
    ),
    "service.create": (
        lambda s, a: documents.create(s.db, a, "report", "D2", None),
        EDITOR,
    ),
    "service.save": (
        lambda s, a: documents.save(s.db, a, s.document_id, version=1, name="x"),
        EDITOR,
    ),
    "service.restore": (
        lambda s, a: documents.restore(s.db, a, s.document_id, 1),
        EDITOR,
    ),
    "service.write_version": (
        lambda s, a: documents.write_version(
            s.db, a, s.db.get(Document, s.document_id), ReportBody(), message_id=None
        ),
        EDITOR,
    ),
    "service.duplicate": (
        lambda s, a: documents.duplicate(s.db, a, s.document_id),
        EDITOR,
    ),
    "service.delete": (lambda s, a: documents.delete(s.db, a, s.document_id), EDITOR),
    "service.keep": (lambda s, a: documents.keep(s.db, a, s.document_id), EDITOR),
    "service.undo_message": (
        lambda s, a: documents.undo_message(s.db, a, uuid.uuid4()),
        EDITOR,
    ),
    "reports.edit_text": (
        lambda s, a: document_reports.edit_text(s.db, a, s.document_id, "", "x"),
        EDITOR,
    ),
    "citations.settle": (
        lambda s, a: citations.settle(
            s.db, a, ReportBody(), previous=None, message_id=None
        ),
        EDITOR,
    ),
    "control.cancel_run": (lambda s, a: control.cancel_run(s.db, a, s.run()), EDITOR),
    "control.cancel_and_follow_up": (
        lambda s, a: control.cancel_and_follow_up(s.db, a, s.run()),
        EDITOR,
    ),
    "control.cancel_session_run": (
        lambda s, a: control.cancel_session_run(s.db, a, s.run(), s.session.id),
        EDITOR,
    ),
    "control.delete_run": (
        lambda s, a: control.delete_run(s.db, a, s.run()),
        EDITOR,
    ),
    "dispatch.dispatch_run": (
        lambda s, a: dispatch.dispatch_run(
            s.db,
            access=a,
            backend=_remote_backend(),
            params=RunCreateParams(workflow="wf", snakemake_args=["--touch"]),
        ),
        EDITOR,
    ),
    "dispatch.resolve_run_target": (
        lambda s, a: dispatch.resolve_run_target(s.db, access=a),
        EDITOR,
    ),
    "source.prepare_source": (lambda s, a: prepare_source(s.db, a), EDITOR),
    "session.create_session": (
        lambda s, a: create_session(
            s.db,
            a,
            AgentSessionCreate(project_id=s.project.id),
        ),
        EDITOR,
    ),
    "fork.fork_session": (
        lambda s, a: agent_fork.fork_session(s.db, a, a.user, s.session, _id()),
        VIEWER,
    ),
    "turn_open.start_interactive_turn": (
        lambda s, a: turn_open.start_interactive_turn(s.db, a, s.session, "hi"),
        EDITOR,
    ),
    "turn_open.start_regenerate_turn": (
        lambda s, a: turn_open.start_regenerate_turn(s.db, a, s.session, _id()),
        EDITOR,
    ),
    "versions.set_active_version": (
        lambda s, a: versions.set_active_version(s.db, a, s.session, _id(), 1),
        EDITOR,
    ),
    "close.close_study_for_run": (
        lambda s, a: close_study_for_run(s.db, a, s.session, _id()),
        EDITOR,
    ),
    "leftovers.record_leftovers": (
        lambda s, a: leftovers.record_leftovers(s.db, a, s.session),
        EDITOR,
    ),
    "leftovers.revert_leftovers": (
        lambda s, a: leftovers.revert_leftovers(s.db, a, s.session, [], turn_id=_id()),
        EDITOR,
    ),
    "leftovers.relist_leftovers": (
        lambda s, a: leftovers.relist_leftovers(s.db, a, s.session, set()),
        EDITOR,
    ),
    "edit.settle_spec": (
        lambda s, a: study_edit.settle_spec(s.db, a, s.session, "question", "x", "y"),
        EDITOR,
    ),
    "edit.drop_spec": (
        lambda s, a: study_edit.drop_spec(s.db, a, s.session, "question"),
        EDITOR,
    ),
    "edit.write_bundle": (
        lambda s, a: study_edit.write_bundle(s.db, a, s.session, _bundle()),
        EDITOR,
    ),
    "monitors.arm_by_subject": (
        lambda s, a: monitors.arm_by_subject(
            s.db, access=a, session=s.session, subject_id=_id(), timeout=None
        ),
        EDITOR,
    ),
    "backends.add_backend": (
        lambda s, a: add_backend(s.db, a, alias="z3"),
        EDITOR,
    ),
    "change_run.prepare_change_run": (
        lambda s, a: prepare_change_run(
            s.db,
            a,
            s.session,
            configfile="config.yaml",
            reference=None,
            targets=None,
        ),
        EDITOR,
    ),
    "submit.submit_bundle": (
        lambda s, a: submit_bundle(
            s.db, a, s.session, backend=None, require_review=False
        ),
        EDITOR,
    ),
    "review.fold_for_review": (
        lambda s, a: fold_for_review(s.db, a, s.session),
        EDITOR,
    ),
    "turn_changes.save_record": (
        lambda s, a: turn_changes.save_record(s.db, a, _id(), {}),
        EDITOR,
    ),
    "turn_undo.undo_turn": (
        lambda s, a: turn_undo.undo_turn(s.db, a, s.session.id, _id()),
        EDITOR,
    ),
    "turn_actions.start_session_run": (
        lambda s, a: turn_actions.start_session_run(
            s.db,
            a,
            s.session,
            configfile="c.yaml",
            targets=None,
            snakemake_args=None,
            backend=None,
        ),
        EDITOR,
    ),
    "turn_actions.cancel_session_run_action": (
        lambda s, a: turn_actions.cancel_session_run_action(s.db, a, s.session, _id()),
        EDITOR,
    ),
    "turn_actions.submit_session_bundle": (
        lambda s, a: turn_actions.submit_session_bundle(
            s.db,
            a,
            s.session,
            backend=None,
            require_review=False,
        ),
        EDITOR,
    ),
    "turn_actions.exec_live_run": (
        lambda s, a: turn_actions.exec_live_run(s.db, a, s.session),
        EDITOR,
    ),
    "turn_actions.arm_session_monitor": (
        lambda s, a: turn_actions.arm_session_monitor(
            s.db, a, s.session, subject_id=_id(), timeout=None
        ),
        EDITOR,
    ),
    "files.read_project_file": (
        lambda s, a: agent_files.read_project_file(s.db, a, "a.txt", 10),
        EDITOR,
    ),
    "files.fetch_project_files": (
        lambda s, a: agent_files.fetch_project_files(s.db, a, ["a.txt"]),
        EDITOR,
    ),
    "service.place_charts": (
        lambda s, a: boards_service.place_charts(
            s.db, a, "results", "n.record", [_place_item()], None
        ),
        EDITOR,
    ),
    "service.point_entry": (
        lambda s, a: boards_service.point_entry(
            s.db, a, "results", "n.record", "balance-week", s.document_id
        ),
        EDITOR,
    ),
    "adjust.adjust_chart": (
        lambda s, a: adjust_chart(
            s.db,
            a,
            Address.parse(f"chart:{s.document_id}"),
            compare_body(),
            scope=None,
            message_id=None,
            session_id=None,
        ),
        EDITOR,
    ),
    "address.point_at": (
        lambda s, a: point_at(
            s.db,
            a,
            Address.parse("network:n.record#results/balance-week"),
            s.document_id,
        ),
        EDITOR,
    ),
    "service.add_entry": (
        lambda s, a: boards_service.add_entry(
            s.db,
            a,
            "results",
            "n.record",
            AddEntry(definition=_place_item().definition, title="Capacity"),
        ),
        EDITOR,
    ),
    "service.reorder": (
        lambda s, a: boards_service.reorder(s.db, a, "results", "n.record", []),
        EDITOR,
    ),
    "service.remove_entry": (
        lambda s, a: boards_service.remove_entry(
            s.db, a, "results", "n.record", "emissions"
        ),
        EDITOR,
    ),
    "service.restore_entry": (
        lambda s, a: boards_service.restore_entry(
            s.db, a, "results", "n.record", "emissions"
        ),
        EDITOR,
    ),
}


def _place_item() -> PlaceDefinition:
    return PlaceDefinition.model_validate(
        {
            "definition": {
                "source": "capacity_map",
                "networks": ["n.record"],
                "query": {"metric": "optimal_capacity", "bus_carrier": "AC"},
            }
        }
    )


READS: dict[str, Call] = {
    "attached.list_runs": lambda _s, a: list_runs(a),
    "project.project_response": lambda s, a: project_service.project_response(
        s.project, a
    ),
    "queries.run_response": lambda s, a: run_response(s.db, s.stored_run(), a),
    "queries.run_summary": lambda s, a: run_summary(
        run := s.stored_run(), a, run_cost(s.db, run.id)
    ),
    "records.network_detail": lambda s, a: records.network_detail(s.db, a, "n.record"),
    "run_view.get_project_run": lambda s, a: get_project_run(s.db, a, _id()),
    "turn_actions.session_run_view": lambda s, a: turn_actions.session_run_view(
        s.db, a, s.session, _id(), log_lines=1
    ),
    "document_actions.list_documents_action": lambda s, a: (
        document_actions.list_documents_action(s.db, a, "report")
    ),
    "document_actions.read_document_action": lambda s, a: (
        document_actions.read_document_action(s.db, a, f"report:{s.document_id}", None)
    ),
    "document_actions.target_report": lambda s, a: document_actions.target_report(
        s.db, a, "d", None
    ),
    "service.read": lambda s, a: documents.read(s.db, a, s.document_id),
    "service.resolve": lambda s, a: documents.resolve(
        s.db, a, Address.parse(f"report:{s.document_id}")
    ),
    "service.list_documents": lambda s, a: documents.list_documents(s.db, a, "report"),
    "service.versions": lambda s, a: documents.versions(s.db, a, s.document_id),
    "chat_uses.chat_uses": lambda s, a: chat_uses(s.db, a, s.document_id),
    "uses.uses_of": lambda s, a: uses_of(
        s.db, a, Address.parse(f"report:{s.document_id}")
    ),
    "reports.candidates": lambda s, a: document_reports.candidates(s.db, a),
    "reports.resolve_slug": lambda s, a: document_reports.resolve_slug(s.db, a, "d"),
    "service.board": lambda s, a: boards_service.board(s.db, a, "results", "n.record"),
    "kinds.open_compare": lambda s, a: open_compare(s.db, a, str(s.stored_run_id)),
    "service.compare_view": lambda s, a: boards_service.compare_view(
        s.db, a, str(s.stored_run_id)
    ),
    "service.resolve_figure": lambda s, a: boards_service.resolve_figure(
        s.db, a, "results", "n.record", "balance-week"
    ),
    "placed.check_placed": lambda s, a: check_placed(
        s.db, a, s.document_id, compare_body()
    ),
    "address.resolve_address": lambda s, a: resolve_address(
        s.db, a, Address.parse("network:n.record#results/balance-week")
    ),
    "address.locate": lambda s, a: locate(
        s.db, a, Address.parse("network:n.record#results/balance-week")
    ),
    "resolve.resolve_chart": lambda s, a: resolve_chart(
        s.db, a, Address.parse("network:n.record#results/balance-week")
    ),
    "chart_readback.read_chart_action": lambda s, a: chart_readback.read_chart_action(
        s.db, a, f"report:{s.document_slug}#charts/a"
    ),
    "turn_changes.live_card": lambda s, a: turn_changes.live_card(
        s.db, a, turn_changes.TurnChanges()
    ),
    "stage.resolve_surface": lambda s, a: stage.resolve_surface(
        s.db, a, f"report:{s.document_slug}"
    ),
    "stage.resolve_shown": lambda s, a: stage.resolve_shown(
        s.db, a, f"report:{s.document_slug}"
    ),
    "walk.read_walk": lambda s, a: walk.read_walk(
        s.db, a, s.session.id, "s1", chat_graph()
    ),
}

# ``access.policy`` is the gate itself (``require``, ``satisfies``, ``resolved_role``),
# not a service that acts under one.
CENSUS_SKIPPED_MODULES = {
    "pypsa_app.backend.services.access.policy",
    # Response builders under the access the document service already gated.
    "pypsa_app.backend.services.documents.responses",
}


def _takes_access(func: Callable[..., object]) -> bool:
    for param in inspect.signature(func).parameters.values():
        annotation = param.annotation
        text = (
            annotation
            if isinstance(annotation, str)
            else getattr(annotation, "__name__", "")
        )
        if text.endswith("Access"):
            return True
    return False


def _census() -> set[str]:
    found: set[str] = set()
    for info in pkgutil.walk_packages(
        services_pkg.__path__, services_pkg.__name__ + "."
    ):
        if info.name in CENSUS_SKIPPED_MODULES:
            continue
        module = importlib.import_module(info.name)
        for name, func in vars(module).items():
            if (
                inspect.isfunction(func)
                and not name.startswith("_")
                and func.__module__ == info.name
                and _takes_access(func)
            ):
                found.add(f"{info.name.rsplit('.', 1)[-1]}.{name}")
    return found


def test_every_service_taking_an_access_is_in_exactly_one_table() -> None:
    census = _census()

    unlisted = sorted(census - GATED.keys() - READS.keys())
    both = sorted(GATED.keys() & READS.keys())
    stale = sorted((GATED.keys() | READS.keys()) - census)

    assert not unlisted, f"classify these in GATED or READS: {unlisted}"
    assert not both, f"in both tables: {both}"
    assert not stale, f"listed but not in the census: {stale}"


class WriteTrace:
    """Statements that write, and a snapshot of the project's workdir."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.statements: list[str] = []

    def _snapshot(self) -> frozenset[tuple[str, int, int]]:
        root = project_dir(self.project)
        if not root.exists():
            return frozenset()
        return frozenset(
            (str(path.relative_to(root)), path.stat().st_mtime_ns, path.stat().st_size)
            for path in root.rglob("*")
        )

    def __enter__(self) -> Self:
        self.before = self._snapshot()
        event.listen(get_engine(), "before_cursor_execute", self._record)
        return self

    def __exit__(self, *_exc: object) -> None:
        event.remove(get_engine(), "before_cursor_execute", self._record)

    def _record(
        self,
        _conn: Connection,
        _cursor: object,
        statement: str,
        *_rest: object,
    ) -> None:
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
        if verb in WRITE_VERBS:
            self.statements.append(statement)

    @property
    def files_changed(self) -> bool:
        return self._snapshot() != self.before


async def _call(call: Call, setup: Setup, access: Access) -> object:
    result = call(setup, access)
    if inspect.isawaitable(result):
        return await result
    return result


def _sentence(minimum: ProjectRole) -> str:
    return f"You need the {minimum.value} role on this project."


def _is_gate(refusal: object, minimum: ProjectRole) -> bool:
    return (
        isinstance(refusal, ForbiddenError)
        and refusal.status_code == 403
        and refusal.detail == _sentence(minimum)
    )


async def test_every_gated_service_refuses_below_its_role_before_any_write(
    db: Session,
) -> None:
    """No refusal writes, so all of them share one project."""
    setup = Setup(db)
    below = {
        VIEWER: [setup.outsider],
        EDITOR: [setup.viewer],
        OWNER: [setup.viewer, setup.editor],
    }
    wrong: dict[str, object] = {}

    for name, (call, minimum) in GATED.items():
        for access in below[minimum]:
            refusal: object = "not refused"
            with WriteTrace(setup.project) as trace:
                try:
                    await _call(call, setup, access)
                except Exception as exc:  # noqa: BLE001 - reported below
                    refusal = exc
            if not _is_gate(refusal, minimum):
                wrong[name] = refusal
            elif trace.statements or trace.files_changed:
                wrong[name] = trace.statements or "a file changed"

    assert wrong == {}


async def test_every_gated_service_lets_its_minimum_role_past_the_gate(
    db: Session,
) -> None:
    refused = []

    for name, (call, minimum) in GATED.items():
        setup = Setup(db)
        access = {VIEWER: setup.viewer, EDITOR: setup.editor, OWNER: setup.owner}
        try:
            await _call(call, setup, access[minimum])
        except Exception as exc:  # noqa: BLE001 - any refusal but the gate's got past it
            if _is_gate(exc, minimum):
                refused.append(name)
            db.rollback()

    assert refused == []


async def test_every_read_writes_nothing_for_a_viewer(db: Session) -> None:
    setup = Setup(db)
    wrote = {}

    for name, call in READS.items():
        with WriteTrace(setup.project) as trace:
            try:
                await _call(call, setup, setup.viewer)
            except DomainError:
                pass
        if trace.statements or trace.files_changed:
            wrote[name] = trace.statements

    assert wrote == {}


def test_the_tracer_sees_a_write_and_the_snapshot_a_file(db: Session) -> None:
    setup = Setup(db)

    with WriteTrace(setup.project) as trace:
        documents.create(db, setup.editor, "report", "T", None)

    assert any(s.lstrip().upper().startswith("INSERT") for s in trace.statements)

    with WriteTrace(setup.project) as trace:
        root = project_dir(setup.project)
        root.mkdir(parents=True, exist_ok=True)
        (root / "traced.txt").write_text("x")

    assert trace.files_changed


# --- dependencies answer "may see" only ----------------------------------------


@pytest.mark.parametrize(
    "dependency",
    [
        deps.require_project,
        deps.require_run,
        deps.require_editable_session,
        deps.resolve_body_project,
    ],
)
def test_a_dependency_takes_no_minimum_role(dependency: Callable[..., Any]) -> None:
    assert "minimum" not in inspect.signature(dependency).parameters


def test_the_loaders_return_none_for_an_unknown_id_and_load_members(
    db: Session,
) -> None:
    setup = Setup(db)
    run = add_run(db, project=setup.project)

    assert load_run(db, uuid.uuid4()) is None
    loaded_run = load_run(db, run.id)
    assert loaded_run is not None
    assert "members" in loaded_run.project.__dict__


def test_require_editable_session_loads_the_projects_members(db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    session = mint_turn(db, owner, project)
    db.expire_all()

    request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})
    result = deps.require_editable_session(request, session.id, db, owner)

    assert "members" in result.model.project.__dict__
    assert result.access.role == ProjectRole.OWNER


# --- routes: the same 403 for a viewer, 404 for a stranger -----------------------


def _route_calls(project: Project, report: DocumentResponse):
    editor_sentence = _sentence(EDITOR)
    owner_sentence = _sentence(OWNER)
    return [
        (
            "patch",
            f"/projects/{project.id}",
            {"name": "renamed"},
            owner_sentence,
            "Project not found",
        ),
        (
            "post",
            f"/projects/{project.id}/members",
            {"user_id": str(uuid.uuid4()), "role": "viewer"},
            owner_sentence,
            "Project not found",
        ),
        (
            "put",
            f"/projects/{project.id}/documents/{report.id}",
            {"kind": "report", "version": 1, "name": "x"},
            editor_sentence,
            "Project not found",
        ),
    ]


def test_routes_answer_403_for_a_viewer_and_404_for_a_stranger(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    report = documents.create(
        db, editor_access(project, owner, OWNER), "report", "R", None
    )
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    stranger = add_user(db)
    client = TestClient(app)
    trace = WriteTrace(project)

    authenticate_as(app, viewer)
    with trace:
        for method, url, body, sentence, _ in _route_calls(project, report):
            res = getattr(client, method)(url, json=body)
            assert res.status_code == 403, url
            assert res.json()["detail"] == sentence
    assert trace.statements == []
    assert not trace.files_changed

    authenticate_as(app, stranger)
    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        for method, url, body, _, not_found in _route_calls(project, report):
            res = getattr(client, method)(url, json=body)
            assert res.status_code == 404, url
            assert res.json()["detail"] == not_found
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_a_stranger_gets_404_on_every_read_and_leaves_no_audit_line(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    report = documents.create(
        db, editor_access(project, owner, OWNER), "report", "R", None
    )
    session = mint_turn(db, owner, project)
    run = add_run(db, project=project)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        for url in (
            f"/projects/{project.id}",
            f"/projects/{project.id}/documents/{report.id}",
            f"/runs/{run.id}",
            f"/agent/sessions/{session.id}",
        ):
            assert client.get(url).status_code == 404, url
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_an_admin_non_member_reads_a_closed_project_with_one_audit_line(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db))
    authenticate_as(app, admin_user(db))

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert len([r for r in caplog.records if r.message == "admin.override"]) == 1
