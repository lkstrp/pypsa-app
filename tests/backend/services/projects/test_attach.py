"""Bringing a registered run's files into a project as clones."""

from __future__ import annotations

import contextlib
import os
import shutil
from typing import TYPE_CHECKING

import pytest
import yaml
from sqlalchemy import select

from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import RunStatus, User, WorkdirWrite
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.services.projects.attach import (
    SolvedFile,
    attach_registered_run,
)
from pypsa_app.backend.services.runs.live import RunInProgressError
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    project_dir,
    store_dir,
)
from pypsa_app.backend.workdir.record import convert_to_record
from tests.support.git import mark_checkout
from tests.support.networks import write_nc
from tests.support.shared import built_once
from tests.support.users import add_project, editor_access
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

MODEL = "alpha"
SOLVED = "results/alpha-base/networks/solved_2030.nc"
RECORD = "results/alpha-base/networks/solved_2030.record"
REGIONS = "resources/alpha-base/regions.geojson"


@pytest.fixture
def db(engine_db: Session) -> Session:
    return engine_db


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg: the instance's folder of
    registered runs exists only there."""
    return {"mode": "local"}


@pytest.fixture
def project(db: Session) -> Project:
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    project.workflow_sha = "0" * 40
    db.commit()
    mark_checkout(project_dir(project))
    return project


def _registered_run(root: Path) -> None:
    """A folder of registered runs: one converted network, one input file."""
    source = write_nc(root / SOLVED)
    convert_to_record(
        source,
        root / RECORD,
        staging_root=root / "staging",
        origin="converted",
        source_path=SOLVED,
        run_id=None,
        display_name=source.name,
        replace=False,
        currency=None,
    )
    shutil.rmtree(root / "staging", ignore_errors=True)
    (root / REGIONS).parent.mkdir(parents=True)
    (root / REGIONS).write_text("{}")


@pytest.fixture
def shared(project: Project) -> Path:
    """The instance's folder for the model, a copy of the one converted network."""
    runs = settings.registered_runs_path
    assert runs is not None
    root = runs / MODEL
    shutil.copytree(built_once("registered-run", _registered_run), root)
    return root


def _solved(shared: Path) -> list[SolvedFile]:
    return [SolvedFile(path=SOLVED, size=(shared / SOLVED).stat().st_size)]


def test_attach_places_the_network_its_record_and_the_input_files(
    db: Session, project: Project, shared: Path
) -> None:
    out = attach_registered_run(
        db,
        editor_access(project),
        MODEL,
        _solved(shared),
        ["resources/alpha-base/*.geojson", "resources/alpha-base/costs_*.csv"],
    )

    root = project_dir(project)
    assert out.networks == [RECORD]
    assert out.unconverted == []
    assert out.input_files == [REGIONS]
    assert out.missing_inputs == ["resources/alpha-base/costs_*.csv"]
    assert (root / SOLVED).read_bytes() == (shared / SOLVED).read_bytes()
    assert (root / SOLVED).stat().st_mtime_ns == (shared / SOLVED).stat().st_mtime_ns
    assert (root / REGIONS).read_text() == "{}"
    # The staging folder of the attach is gone, and no placed file can be written.
    assert not any((root / ".pypsa-app" / "staging").iterdir())
    assert (root / SOLVED).stat().st_mode & 0o222 == 0


def test_attach_writes_the_runs_config_as_a_file_a_new_run_starts_from(
    db: Session, project: Project, shared: Path
) -> None:
    config = {"run": {"name": "alpha-base"}, "countries": ["DE"]}

    out = attach_registered_run(
        db,
        editor_access(project),
        MODEL,
        _solved(shared),
        reference=("alpha-base", config),
    )

    assert out.config_file == "config/reference/alpha-base.yaml"
    written = yaml.safe_load((project_dir(project) / out.config_file).read_text())
    assert written == config


def test_attach_rewrites_the_reference_config_only_when_it_changes(
    db: Session, project: Project, shared: Path
) -> None:
    def attach(countries: list[str]) -> int:
        reference = ("alpha-base", {"countries": countries})
        attach_registered_run(
            db, editor_access(project), MODEL, [], reference=reference
        )
        return len(db.scalars(select(WorkdirWrite)).all())

    assert attach(["DE"]) == 1
    assert attach(["DE"]) == 1
    assert attach(["FR"]) == 2


def test_attach_refuses_a_reference_folder_linked_out_of_the_project(
    db: Session, project: Project, shared: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (project_dir(project) / "config").mkdir(exist_ok=True)
    (project_dir(project) / "config" / "reference").symlink_to(outside)

    with pytest.raises(ForbiddenError):
        attach_registered_run(
            db, editor_access(project), MODEL, [], reference=("alpha-base", {"a": 1})
        )

    assert not any(outside.iterdir())


def test_a_refused_reference_config_still_queues_the_placed_networks(
    db: Session, project: Project, shared: Path, tmp_path: Path
) -> None:
    shutil.rmtree(shared / RECORD)
    (project_dir(project) / "config").symlink_to(tmp_path)

    with pytest.raises(ForbiddenError):
        attach_registered_run(
            db,
            editor_access(project),
            MODEL,
            _solved(shared),
            reference=("alpha-base", {"a": 1}),
        )

    assert queue.open_job(db, "reconcile", project.id) is not None


@pytest.mark.parametrize("inside", [True, False], ids=["inside", "outside"])
def test_attach_never_changes_the_target_of_a_linked_reference_config(
    db: Session, project: Project, shared: Path, tmp_path: Path, *, inside: bool
) -> None:
    folder = project_dir(project) / "config" / "reference"
    folder.mkdir(parents=True)
    target = (project_dir(project) if inside else tmp_path) / "mine.yaml"
    target.write_text("a: 0\n")
    (folder / "alpha-base.yaml").symlink_to(target)

    with contextlib.suppress(ForbiddenError):
        attach_registered_run(
            db, editor_access(project), MODEL, [], reference=("alpha-base", {"a": 1})
        )

    assert target.read_text() == "a: 0\n"


def test_an_attached_network_is_ready_and_nothing_is_due(
    db: Session, project: Project, shared: Path
) -> None:
    attach_registered_run(db, editor_access(project), MODEL, _solved(shared))

    listing = scan(db, project, live=False)

    assert [(e.path, e.state) for e in listing.entries] == [(RECORD, "ready")]
    assert not listing.due


def test_a_second_attach_leaves_the_files_alone(
    db: Session, project: Project, shared: Path
) -> None:
    patterns = ["resources/alpha-base/*.geojson"]
    attach_registered_run(db, editor_access(project), MODEL, _solved(shared), patterns)

    out = attach_registered_run(
        db, editor_access(project), MODEL, _solved(shared), patterns
    )

    assert out.networks == []
    assert out.input_files == []
    assert out.already_there == [SOLVED, REGIONS]


def test_a_network_without_a_record_is_reported_unconverted(
    db: Session, project: Project, shared: Path
) -> None:
    other = "results/alpha-base/networks/solved_2040.nc"
    write_nc(shared / other)
    file = SolvedFile(path=other, size=(shared / other).stat().st_size)

    out = attach_registered_run(db, editor_access(project), MODEL, [file])

    assert out.unconverted == [other]
    assert (project_dir(project) / other).is_file()
    assert queue.open_job(db, "reconcile", project.id) is not None


def test_a_retry_reports_the_record_already_placed_as_a_network(
    db: Session, project: Project, shared: Path
) -> None:
    attach_registered_run(db, editor_access(project), MODEL, _solved(shared))
    (project_dir(project) / SOLVED).unlink()

    out = attach_registered_run(db, editor_access(project), MODEL, _solved(shared))

    assert out.networks == [RECORD]
    assert out.unconverted == []


def test_attach_refuses_a_parent_linked_out_of_the_project(
    db: Session, project: Project, shared: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (project_dir(project) / "resources").symlink_to(outside)

    with pytest.raises(ForbiddenError):
        attach_registered_run(
            db, editor_access(project), MODEL, [], ["resources/alpha-base/*.geojson"]
        )

    assert not any(outside.iterdir())


def test_attach_never_writes_through_a_dangling_link_into_the_store(
    db: Session, project: Project, shared: Path
) -> None:
    target = store_dir() / "objects" / "absent"
    leaf = project_dir(project) / REGIONS
    leaf.parent.mkdir(parents=True)
    leaf.symlink_to(target)

    out = attach_registered_run(
        db, editor_access(project), MODEL, [], ["resources/alpha-base/*.geojson"]
    )

    assert out.already_there == [REGIONS]
    assert not target.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a chmod 000 folder")
def test_an_unreadable_record_folder_is_never_published(
    db: Session, project: Project, shared: Path
) -> None:
    locked = shared / RECORD / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError):
            attach_registered_run(db, editor_access(project), MODEL, _solved(shared))
    finally:
        locked.chmod(0o755)

    assert not (project_dir(project) / RECORD).exists()


def test_attach_refuses_a_shared_file_of_another_size(
    db: Session, project: Project, shared: Path
) -> None:
    file = SolvedFile(path=SOLVED, size=1)

    with pytest.raises(NotFoundError, match="missing or not the run's file"):
        attach_registered_run(db, editor_access(project), MODEL, [file])

    assert not (project_dir(project) / "results").exists()


def test_attach_refuses_a_project_file_of_another_size(
    db: Session, project: Project, shared: Path
) -> None:
    held = project_dir(project) / SOLVED
    held.parent.mkdir(parents=True)
    held.write_bytes(b"other")

    with pytest.raises(UnprocessableError, match="another size"):
        attach_registered_run(db, editor_access(project), MODEL, _solved(shared))

    assert held.read_bytes() == b"other"


def test_attach_takes_no_path_that_leaves_the_checkout_or_is_hidden(
    db: Session, project: Project, shared: Path
) -> None:
    paths = ["../outside.nc", "/etc/passwd", ".git/config"]
    refused = {}

    for path in paths:
        file = SolvedFile(path=path, size=1)
        try:
            attach_registered_run(db, editor_access(project), MODEL, [file])
        except UnprocessableError as exc:
            refused[path] = "not a path inside" in exc.detail

    assert refused == dict.fromkeys(paths, True)


def test_attach_refuses_a_model_the_instance_holds_no_runs_of(
    db: Session, project: Project, shared: Path
) -> None:
    with pytest.raises(NotFoundError, match="no registered runs of beta"):
        attach_registered_run(db, editor_access(project), "beta", _solved(shared))


def test_attach_refuses_while_a_run_is_live(
    db: Session, project: Project, shared: Path
) -> None:
    add_live_run(db, project, RunStatus.RUNNING)

    with pytest.raises(RunInProgressError):
        attach_registered_run(db, editor_access(project), MODEL, _solved(shared))


def test_attach_refuses_a_project_without_its_checkout(
    db: Session, project: Project, shared: Path
) -> None:
    project.workflow_sha = None
    db.commit()

    with pytest.raises(WorkflowNotReadyError):
        attach_registered_run(db, editor_access(project), MODEL, _solved(shared))
