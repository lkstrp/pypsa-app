"""Applying a run's fetched files to the project folder and settling the run."""

from __future__ import annotations

import os
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project, RunDelivery, RunStatus, StudyRun
from pypsa_app.backend.services.runs import control, delivery
from pypsa_app.backend.services.runs.compute import slurm_transport
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import (
    SlurmSshBackendSpec,
)
from pypsa_app.backend.workdir.paths import (
    ensure_app_dir,
    rebuild_marker,
    write_project_identity,
)
from pypsa_app.backend.workdir.record import read_stamp
from runner import DeliveryHeld, DeliveryLost, RsyncTransfer
from tests.support.delivery import (
    fetched_of,
    file_item,
    folder_project,
    folder_run,
    run_dir,
)
from tests.support.networks import check_by_study, write_nc
from tests.support.settings import settings_override
from tests.support.study import study_of, study_run
from tests.support.users import editor_access

if TYPE_CHECKING:
    from pathlib import Path

FILES = {"Snakefile": "rule all:\n", "a.txt": "a\n", "b.txt": "b\n", ".gitignore": ""}


class Crash(BaseException):
    """The process dying, which no handler of the code under test sees."""


@pytest.fixture
def world(engine_db, tmp_path: Path):
    user, project, wd = folder_project(engine_db, tmp_path, FILES)
    run = folder_run(engine_db, project, user)
    return engine_db, user, project, wd, run


def _tree(wd: Path) -> dict[str, str]:
    return {
        p.relative_to(wd).as_posix(): p.read_text()
        for p in sorted(wd.rglob("*"))
        if p.is_file() and p.relative_to(wd).parts[0] not in (".git", ".pypsa-app")
    }


def _fetched(world, **kwargs):
    _, _, project, _, run = world
    kwargs.setdefault("base", {"a.txt": "a\n", "b.txt": "b\n"})
    kwargs.setdefault("run", {"a.txt": "a2\n", "b.txt": "b2\n", "c/new.txt": "n\n"})
    return fetched_of(project, run.id, **kwargs)


def _settled(world, state="delivered", note=None) -> bool:
    db, _, _, _, run = world
    done = delivery.settle_delivery(run.id, state, note)
    db.refresh(run)
    return done


async def test_applying_twice_keeps_folder_and_list(world) -> None:
    _, _, _, wd, run = world
    (wd / "b.txt").write_text("mine\n")
    fetched = _fetched(world)
    await delivery.apply_fetched(str(run.id), wd, fetched)
    (wd / "c" / "new.txt").unlink()
    (wd / "a.txt").write_text("edited\n")
    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert _tree(wd) == {
        ".gitignore": "",
        "Snakefile": "rule all:\n",
        "a.txt": "edited\n",
        "b.txt": "mine\n",
    }
    assert _settled(world)
    assert run.files_not_applied == ["b.txt"]
    assert run.delivery == RunDelivery.DONE
    assert not run_dir(wd, run.id).exists()


def _crash_writing(monkeypatch, path: str) -> None:
    """Die right after `path` has its new content."""
    call = "replace" if path == "b.txt" else "link"
    real = getattr(os, call)

    def crashing(src, dst, **kwargs):
        real(src, dst, **kwargs)
        if dst == path.rsplit("/", 1)[-1]:
            raise Crash

    monkeypatch.setattr(os, call, crashing)


def _crash_before_writing(monkeypatch) -> None:
    """Die as the second file is about to be prepared for its place."""
    real = os.fchmod
    calls = []

    def crashing(fd, mode):
        calls.append(fd)
        if len(calls) == 2:
            raise Crash
        real(fd, mode)

    monkeypatch.setattr(os, "fchmod", crashing)


@pytest.mark.parametrize("path", [None, "b.txt", "c/new.txt"])
async def test_a_crash_midway_finishes_on_retry(world, monkeypatch, path) -> None:
    _, _, _, wd, run = world
    fetched = _fetched(world)
    if path is None:
        _crash_before_writing(monkeypatch)
    else:
        _crash_writing(monkeypatch, path)
    with pytest.raises(Crash):
        await delivery.apply_fetched(str(run.id), wd, fetched)
    monkeypatch.undo()
    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert _tree(wd)["b.txt"] == "b2\n"
    assert _tree(wd)["c/new.txt"] == "n\n"
    _settled(world)
    assert run.files_not_applied == []


@pytest.mark.parametrize("path", ["c/new.txt", "b.txt"])
async def test_a_file_dropped_after_a_crash_stays_dropped(
    world, monkeypatch, path
) -> None:
    _, _, _, wd, run = world
    fetched = _fetched(world)
    _crash_writing(monkeypatch, path)
    with pytest.raises(Crash):
        await delivery.apply_fetched(str(run.id), wd, fetched)
    monkeypatch.undo()
    (wd / path).unlink()
    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert not (wd / path).exists()
    _settled(world)
    assert run.files_not_applied == [path]


async def test_a_folder_gone_during_the_fetch_holds_and_is_not_lost(world) -> None:
    db, _, _, wd, run = world
    moved = wd.with_name("moved")
    transfer = RsyncTransfer(tier=None, commit=delivery.commit_folder)

    class FolderGoes:
        async def deliver_results(self, job_id: str, workdir: str) -> object:
            wd.rename(moved)
            # With no site, the record of the send is missed before any ssh call.
            return await transfer.collect(None, job_id, workdir)

    assert not await delivery.deliver_run(run.id, FolderGoes())

    db.refresh(run)
    assert (run.delivery, run.delivery_note) == (
        RunDelivery.PENDING,
        delivery.FOLDER_MISSING,
    )


async def test_a_missing_folder_never_reaches_the_backend(world) -> None:
    db, _, _, wd, run = world
    wd.rename(wd.with_name("moved"))

    # There is no backend, and without the folder the cluster is not asked.
    assert not await delivery.deliver_run(run.id, None)

    db.refresh(run)
    assert (run.delivery, run.delivery_note) == (
        RunDelivery.PENDING,
        delivery.FOLDER_MISSING,
    )
    assert not wd.exists()


def _put_sent(wd: Path, path: str) -> None:
    """Put "m" at `path` as `fetched_of` records it in what was sent."""
    file = wd / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("m")
    file.chmod(0o644)
    mtime = file_item(path, "m").mtime_ns
    os.utime(file, ns=(mtime, mtime))


def _sent_marker(wd: Path) -> str:
    _put_sent(wd, "marker")
    return "marker"


async def test_the_delivery_clears_markers_after_the_outputs(
    world, monkeypatch
) -> None:
    _, _, _, wd, run = world
    marker = _sent_marker(wd)
    base = {marker: "m", "b.txt": "b\n"}
    fetched = _fetched(world, base=base, cleared=[marker])
    _crash_writing(monkeypatch, "b.txt")
    with pytest.raises(Crash):
        await delivery.apply_fetched(str(run.id), wd, fetched)
    monkeypatch.undo()
    assert (wd / marker).exists()

    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert not (wd / marker).exists()


async def test_the_delivery_clears_unfinished_outputs(world) -> None:
    _, _, _, wd, run = world
    files = ["x.txt", "gone/deep/part", "finished/old"]
    for path in [*files, "marker"]:
        _put_sent(wd, path)
    fetched = _fetched(
        world,
        base=dict.fromkeys([*files, "marker"], "m"),
        run={"finished/new": "whole\n"},
        cleared=[*files, "gone/deep", "gone", "marker"],
    )

    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert _tree(wd) == {**FILES, "finished/new": "whole\n"}
    assert not (wd / "gone").exists()


async def test_the_delivery_keeps_unfinished_outputs_the_user_wrote(world) -> None:
    _, _, _, wd, run = world
    files = ["x.txt", "folder/part", "marker", "rewritten-marker"]
    for path in files:
        _put_sent(wd, path)
    fetched = _fetched(
        world,
        base=dict.fromkeys(files, "m"),
        run={},
        cleared=["x.txt", "folder/part", "folder", "marker", "rewritten-marker"],
    )
    mine = dict.fromkeys(["x.txt", "folder/mine.txt", "rewritten-marker"], "mine\n")
    for path, text in mine.items():
        (wd / path).write_text(text)

    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert _tree(wd) == {**FILES, **mine}


async def test_a_finished_delivery_is_not_done_again(world) -> None:
    _, _, _, wd, run = world
    marker = _sent_marker(wd)
    fetched = _fetched(world, base={marker: "m"}, cleared=[marker])
    await delivery.apply_fetched(str(run.id), wd, fetched)
    _sent_marker(wd)

    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert (wd / marker).exists()


async def test_cleanup_removes_finished_runs_and_no_others(world) -> None:
    _, _, project, wd, run = world
    await delivery.apply_fetched(str(run.id), wd, _fetched(world))
    waiting = uuid.uuid4()
    fetched_of(project, waiting, run={"c.txt": "c\n"})
    stray = run_dir(wd, run.id).parent / ".DS_Store"
    stray.write_text("finder")
    log = run_dir(wd, run.id) / "console.log"
    log.write_text("log")

    delivery.drop_finished_records(wd)

    assert [p.name for p in run_dir(wd, run.id).iterdir()] == ["console.log"]
    assert (run_dir(wd, waiting) / "incoming" / "c.txt").exists()
    assert stray.exists()


async def test_a_missing_folder_holds_the_delivery(world, monkeypatch) -> None:
    _, _, _, wd, run = world
    fetched = _fetched(world)
    moved = wd.with_name("moved")
    real = os.stat

    def vanishing(target, *args, **kwargs):
        # The look at the local file, after its folder is open.
        if target == "a.txt" and "dir_fd" in kwargs and wd.exists():
            wd.rename(moved)
        return real(target, *args, **kwargs)

    monkeypatch.setattr(os, "stat", vanishing)
    with pytest.raises(DeliveryHeld):
        await delivery.apply_fetched(str(run.id), wd, fetched)
    monkeypatch.undo()
    with pytest.raises(DeliveryHeld):
        await delivery.apply_fetched(str(run.id), wd, fetched)
    assert not wd.exists()

    moved.rename(wd)
    await delivery.apply_fetched(str(run.id), wd, fetched)
    assert _tree(wd)["a.txt"] == "a2\n"
    _settled(world)
    assert run.files_not_applied == []


async def test_a_lost_staged_file_is_listed(world) -> None:
    _, _, _, wd, run = world
    fetched = _fetched(world)
    (fetched.staging / "a.txt").unlink()
    await delivery.apply_fetched(str(run.id), wd, fetched)

    assert _tree(wd)["b.txt"] == "b2\n"
    _settled(world)
    assert run.files_not_applied == ["a.txt"]


async def test_links_are_applied(world) -> None:
    _, _, _, wd, run = world
    fetched = _fetched(world, run={}, links={"latest": "a.txt"})
    await delivery.apply_fetched(str(run.id), wd, fetched)
    assert (wd / "latest").readlink().as_posix() == "a.txt"


def test_a_folder_of_another_project_is_not_ready(world) -> None:
    _, _, _, wd, _ = world
    assert delivery.folder_ready(wd)
    copy = wd.with_name("copy")
    shutil.copytree(wd, copy, symlinks=True)
    assert not delivery.folder_ready(copy)
    assert not delivery.folder_ready(wd.with_name("gone"))


async def _mirror_of_project_at(db, path: str) -> str:
    """The mirror a transport of the project registered at `path` answers."""
    project_id = db.scalar(select(Project.id).where(Project.path == path))
    spec = SlurmSshBackendSpec(
        name="c", type="slurm-ssh", host="c", remote_root="/scratch/app"
    )
    return await slurm_transport(spec, project_id).mirror()


async def test_a_new_project_at_an_old_path_never_reaches_the_first_ones_mirror(
    world,
) -> None:
    db, _, project, wd, _ = world
    first = await _mirror_of_project_at(db, str(wd))
    assert first == f"/scratch/app/{project.id}"
    project.path = str(wd.with_name("moved"))
    other = Project(name="Other", path=str(wd))
    db.add(other)
    db.commit()

    assert await _mirror_of_project_at(db, str(wd)) == f"/scratch/app/{other.id}"
    assert await _mirror_of_project_at(db, project.path) == first


async def test_two_folders_of_one_name_get_different_mirrors(world, tmp_path) -> None:
    db, *_ = world
    paths = [str(tmp_path / parent / "model") for parent in ("a", "b")]
    db.add_all([Project(name=f"m{i}", path=p) for i, p in enumerate(paths)])
    db.commit()

    first, second = [await _mirror_of_project_at(db, p) for p in paths]

    assert first != second


async def test_a_file_the_history_refuses_holds_with_its_reason(world) -> None:
    _, _, _, wd, run = world
    # Only the server mode can lower the limit of 2000 MB.
    settings_override(mode="server", networks={"max_upload_size_mb": 1})
    fetched = _fetched(world, run={"big.bin": "x" * (2 * 1024 * 1024)})
    with pytest.raises(DeliveryHeld, match=r"big\.bin"):
        await delivery.apply_fetched(str(run.id), wd, fetched)


async def test_a_history_not_ready_holds_with_its_reason(world) -> None:
    db, _, project, wd, run = world
    project.snapshot_version = 1
    db.commit()
    marker = rebuild_marker(wd)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    with pytest.raises(DeliveryHeld, match="not restored yet"):
        await delivery.apply_fetched(str(run.id), wd, _fetched(world))


async def test_a_network_not_applied_is_not_the_runs(world) -> None:
    db, _, project, wd, run = world
    check_by_study(db, project, "mine.nc", "made.nc")
    for name in ("mine.nc", "made.nc"):
        write_nc(wd / name)
    theirs = {"mine.nc": "theirs"}
    await delivery.apply_fetched(str(run.id), wd, _fetched(world, run=theirs))
    assert _settled(world)

    assert run.files_not_applied == ["mine.nc"]
    assert read_stamp(wd / "mine.record").run_id is None
    assert read_stamp(wd / "made.record").run_id == str(run.id)


def test_a_pending_and_a_lost_delivery(world) -> None:
    run = world[4]
    assert not _settled(world, "pending", "the cluster could not be reached")
    assert (run.delivery, run.delivery_note) == (
        RunDelivery.PENDING,
        "the cluster could not be reached",
    )
    assert _settled(world, "none")
    assert (run.delivery, run.delivery_note) == (
        RunDelivery.NONE,
        "the cluster could not be reached",
    )


async def test_a_run_that_sent_nothing_drops_its_old_note(world) -> None:
    db, _, _, _, run = world
    run.started_at = None
    run.delivery_note = "The project folder is missing."
    db.commit()

    # No backend: with nothing sent, the cluster is never asked.
    assert await delivery.deliver_run(run.id, None)
    db.refresh(run)
    assert (run.delivery, run.delivery_note) == (RunDelivery.NONE, None)


async def test_links_left_outside_are_noted(world) -> None:
    _, _, _, wd, run = world
    await delivery.apply_fetched(str(run.id), wd, _fetched(world, outside=2))
    run.delivery_note = "the cluster could not be reached"
    world[0].commit()
    _settled(world)
    assert run.delivery_note == (
        "2 links the run made point outside the project and stay on the cluster."
    )
    # A second settle, after the journal is gone, changes nothing.
    assert _settled(world, "none", "lost")
    assert run.delivery == RunDelivery.DONE
    assert run.delivery_note.startswith("2 links")


async def test_a_folder_gone_before_settling_holds(world) -> None:
    _, _, _, wd, run = world
    await delivery.apply_fetched(str(run.id), wd, _fetched(world))
    moved = wd.with_name("moved")
    wd.rename(moved)

    assert not _settled(world)
    assert run.delivery == RunDelivery.PENDING
    assert run.delivery_note.startswith("The project folder is missing.")
    assert not wd.exists()
    moved.rename(wd)
    assert _settled(world)
    assert run.delivery_note is None


async def test_study_evidence_leaves_out_a_file_not_applied(
    engine_db, tmp_path
) -> None:
    _, project, wd = folder_project(engine_db, tmp_path, FILES)
    study = study_of(engine_db, project)
    run = study_run(
        engine_db,
        study=study,
        status=RunStatus.RUNNING,
        verify=[("solved", "./results/kept.nc"), ("solved", "results/new.nc")],
    )
    (wd / "results").mkdir()
    (wd / "results" / "kept.nc").write_text("mine")
    fetched = fetched_of(
        project, run.id, run={"results/kept.nc": "theirs", "results/new.nc": "new"}
    )
    await delivery.apply_fetched(str(run.id), wd, fetched)
    delivery.settle_delivery(run.id, "delivered", None)

    row = engine_db.get(StudyRun, run.id)
    engine_db.refresh(row)
    assert [e["present"] for e in row.verify_evidence] == [False, True]


def test_the_app_dir_never_creates_a_missing_folder(world) -> None:
    _, _, project, wd, _ = world
    shutil.rmtree(wd)
    for make in (ensure_app_dir, write_project_identity):
        with pytest.raises(NotFoundError, match="the project folder is missing"):
            make(project)
    assert not wd.exists()


async def test_deleting_a_run_removes_the_files_it_still_had_to_deliver(world):
    db, _, project, wd, run = world
    _fetched(world)
    run_id = run.id

    await control.delete_run(db, editor_access(project), run)

    assert not run_dir(wd, run_id).exists()


async def test_a_run_deleted_during_its_fetch_leaves_no_files(world):
    db, _, project, wd, run = world
    run_id = run.id
    await control.delete_run(db, editor_access(project), run)
    fetched = fetched_of(project, run_id, run={"c.txt": "c\n"})

    with pytest.raises(DeliveryLost):
        await delivery.apply_fetched(str(run_id), wd, fetched)

    assert not run_dir(wd, run_id).exists()
