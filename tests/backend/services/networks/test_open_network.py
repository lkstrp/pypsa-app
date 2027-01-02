"""Opening a network that is not converted yet asks for its conversion."""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    NetworkConvertingError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    RunStatus,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.schemas.tables import TableDefinition
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.render import render_chart_response
from pypsa_app.backend.services.maps.render import render_layer
from pypsa_app.backend.services.networks.records import (
    network_detail,
    open_network,
    open_networks,
)
from pypsa_app.backend.services.networks.scan import list_networks
from pypsa_app.backend.services.networks.verdicts import read_verdicts
from pypsa_app.backend.services.tables.render import render_table_request
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import read_stamp
from tests.support.jobs import drain_jobs, open_reconcile_jobs
from tests.support.maps import map_layer
from tests.support.networks import (
    add_available_network,
    convert_in_place,
    cutout_stub_nc,
    listed_states,
    record_verdict,
    write_nc,
)
from tests.support.record_copies import solved_dispatch_network
from tests.support.users import add_project, admin_user, editor_access
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

_TABLE = TypeAdapter(TableDefinition).validate_python


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def available(db: Session, project: Project, rel: str = "a.nc") -> str:
    return add_available_network(db, project, rel, solved_dispatch_network())


def detail(db: Session, project: Project, path: str) -> object:
    found = network_detail(db, editor_access(project), path)
    if found.state != "ready":
        assert found.components_count is None
        assert found.state == "converting"
        raise NetworkConvertingError(path)
    return found.components_count


def chart(db: Session, project: Project, path: str) -> object:
    definition = parse_definition(
        {
            "source": "statistics",
            "form": "stacked_bar",
            "query": {"metric": "supply"},
            "networks": [path],
        }
    )
    return render_chart_response(db, project, definition).data


def table(db: Session, project: Project, path: str) -> object:
    definition = _TABLE(
        {"source": "statistics", "query": {"metric": "supply"}, "networks": [path]}
    )
    return asyncio.run(render_table_request(db, project, definition))


def compare(db: Session, project: Project, path: str) -> object:
    other = "other.record"
    if not (project_dir(project) / "other.nc").exists():
        available(db, project, "other.nc")
    definition = parse_definition(
        {"source": "compare", "networks": [path, other], "query": {"metric": "supply"}}
    )
    return render_chart_response(db, project, definition).data


def layer(db: Session, project: Project, path: str) -> object:
    drawn = map_layer("capacity_map", kind="network", path=path, params={})
    out = asyncio.run(render_layer(db, project, drawn)).root
    assert out.state == "ready"
    return out.hash


READERS: list[Callable[[Session, Project, str], object]] = [
    detail,
    chart,
    table,
    compare,
    layer,
]


def converted(db: Session) -> None:
    db.rollback()
    drain_jobs(kinds=("reconcile",))


@pytest.mark.parametrize("read", READERS, ids=lambda read: read.__name__)
def test_a_read_asks_and_then_answers(db: Session, project: Project, read) -> None:
    path = available(db, project)

    with pytest.raises(NetworkConvertingError):
        read(db, project, path)
    converted(db)
    assert read(db, project, path)

    solved_dispatch_network().export_to_netcdf(project_dir(project) / "a.nc")
    with pytest.raises(NetworkConvertingError):
        read(db, project, path)
    converted(db)
    assert read(db, project, path)


def asked(db: Session, project: Project, rel: str) -> bool:
    db.rollback()
    verdict = read_verdicts(db, project)[rel]
    return (verdict.kind, verdict.transient, verdict.attempts, verdict.retry_at) == (
        VerdictKind.FAILED,
        True,
        0,
        None,
    )


def test_every_network_named_is_asked_for(db: Session, project: Project) -> None:
    paths = [available(db, project, rel) for rel in ("a.nc", "b.nc")]

    with pytest.raises(NetworkConvertingError) as refused:
        open_networks(db, project, paths)

    assert refused.value.body() == {
        "detail": refused.value.detail,
        "code": "network_converting",
        "path": "a.record",
        "state": "converting",
    }
    assert asked(db, project, "a.nc")
    assert asked(db, project, "b.nc")
    assert listed_states(db, project) == {
        "a.record": "converting",
        "b.record": "converting",
    }


def test_simultaneous_opens_make_one_conversion(db: Session, project: Project) -> None:
    path = available(db, project)
    db.commit()
    project_id = project.id
    barrier = threading.Barrier(2)
    outcomes: list[type] = []

    def opening() -> None:
        with new_session() as session:
            mine = session.get(Project, project_id)
            barrier.wait()
            try:
                open_network(session, mine, path)
            except Exception as exc:  # noqa: BLE001 asserted below
                outcomes.append(type(exc))

    threads = [threading.Thread(target=opening) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes == [NetworkConvertingError] * 2
    assert len(open_reconcile_jobs(db, project)) == 1
    converted(db)
    assert open_network(db, project, path).is_dir()


def test_a_viewer_may_open(db: Session, project: Project) -> None:
    path = available(db, project)

    found = network_detail(db, editor_access(project, role=ProjectRole.VIEWER), path)

    assert (found.state, found.effective_role) == ("converting", ProjectRole.VIEWER)
    assert asked(db, project, "a.nc")


def test_an_ask_keeps_the_origin_of_an_upload(db: Session, project: Project) -> None:
    path = available(db, project)
    record_verdict(
        db,
        project,
        project_dir(project),
        "a.nc",
        kind=VerdictKind.NETWORK,
        origin=SourceOrigin.UPLOAD,
    )

    with pytest.raises(NetworkConvertingError):
        open_network(db, project, path)

    assert asked(db, project, "a.nc")
    assert read_verdicts(db, project)["a.nc"].origin is SourceOrigin.UPLOAD


def test_a_failed_network_reports_its_error(db: Session, project: Project) -> None:
    path = available(db, project)
    record_verdict(
        db,
        project,
        project_dir(project),
        "a.nc",
        kind=VerdictKind.FAILED,
        detail="no buses",
        origin=SourceOrigin.CONVERTED,
    )

    with pytest.raises(UnprocessableError, match="no buses"):
        open_network(db, project, path)
    found = network_detail(db, editor_access(project), path)

    assert (found.state, found.error) == ("failed", "no buses")


def test_an_unknown_path_is_not_found(db: Session, project: Project) -> None:
    available(db, project)

    with pytest.raises(NotFoundError):
        open_networks(db, project, ["a.record", "nope.record"])
    with pytest.raises(NotFoundError):
        network_detail(db, editor_access(project), "nope.record")


@pytest.mark.parametrize("replaced", [False, True], ids=["copied", "replaced"])
def test_a_copied_record_never_stands_for_the_file_beside_it(
    db: Session, project: Project, *, replaced: bool
) -> None:
    root = project_dir(project)
    available(db, project, "old/a.nc")
    convert_in_place(project, "old/a.nc")
    shutil.copytree(root / "old", root / "new")
    if replaced:
        write_nc(root / "new/a.nc", name="replaced")
    os.utime(root / "new/a.nc")
    list_networks(db, project)
    converted(db)

    assert network_detail(db, editor_access(project), "new/a.record").state == (
        "converting"
    )
    with pytest.raises(NetworkConvertingError):
        open_network(db, project, "new/a.record")
    converted(db)

    assert read_stamp(open_network(db, project, "new/a.record")).source_path == (
        "new/a.nc"
    )


def test_a_copied_record_beside_no_network_or_no_source_still_reads(
    db: Session, project: Project
) -> None:
    root = project_dir(project)
    available(db, project, "old/a.nc")
    convert_in_place(project, "old/a.nc")
    for folder in ("bare", "cutout"):
        shutil.copytree(root / "old/a.record", root / folder / "a.record")
    cutout_stub_nc(root / "cutout/a.nc")
    list_networks(db, project)
    converted(db)

    for folder in ("bare", "cutout"):
        path = f"{folder}/a.record"
        assert open_network(db, project, path) == root / path


def test_an_ask_a_live_run_holds_back_opens_no_job(
    db: Session, project: Project
) -> None:
    path = available(db, project)
    run = add_live_run(db, project)
    run.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    db.commit()

    with pytest.raises(NetworkConvertingError):
        open_network(db, project, path)
    assert asked(db, project, "a.nc")
    assert len(open_reconcile_jobs(db, project)) == 0

    run.status = RunStatus.COMPLETED
    db.commit()
    with pytest.raises(NetworkConvertingError):
        open_network(db, project, path)
    assert len(open_reconcile_jobs(db, project)) == 1
