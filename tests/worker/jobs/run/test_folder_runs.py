"""A run from a registered folder on the fake cluster: the folder travels both ways.

The user's side of every test happens while the run holds at a gate on the cluster.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import shlex
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
import yaml

from pypsa_app.backend.errors import (
    DeliveryPendingError,
    DomainError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunDelivery, RunStatus, RunTransfer, User
from pypsa_app.backend.services.projects.local import register_project_dir
from pypsa_app.backend.services.runs import control, delivery, transfer
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    refuse_undelivered,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import local_store
from pypsa_app.worker.jobs import delivery as delivery_job
from pypsa_app.worker.jobs import stop
from pypsa_app.worker.jobs._stopping import WorkerStopping, request_stop
from pypsa_app.worker.jobs.run import execute_run
from pypsa_app.worker.jobs.run._outcome import (
    REASON_COMMIT_FAILED,
    WorkflowFailedError,
)
from pypsa_app.worker.timing import REAL
from tests.support.git import add_worktree, git, history_ref_of
from tests.support.pixi import write_fake_pixi
from tests.support.settings import data_dir_apart, settings_override
from tests.support.slurm_shim import (
    cut_rsync,
    record_sends,
    write_slurm_profile,
    write_slurm_shims,
)
from tests.support.study import add_backend, local_git_repo
from tests.support.users import editor_access
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Job, Project

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

_TIMING = dataclasses.replace(
    REAL, monitor_interval=0.1, launch_retry_seconds=0.1, settled_exit_timeout=20.0
)


@pytest.fixture
def settings_overrides(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    return {"mode": "local", "app": data_dir_apart(tmp_path_factory)}


class World:
    """A registered folder, the fake cluster and the runs between them."""

    def __init__(self, db: Session, tmp_path: Path, shims: Path) -> None:
        self.db = db
        self.tmp = tmp_path
        self.shims = shims
        self.remote = tmp_path / "remote"
        self.pixi = self.remote / ".pixi" / "bin"
        self.pixi.mkdir(parents=True)
        self.started = tmp_path / "started"
        self.gate = tmp_path / "gate"
        self.done = tmp_path / "done"
        self.launches = tmp_path / "launches"
        self.user = db.scalar(sa.select(User).where(User.username == "system"))
        self.backend = add_backend(db, "cluster", kind="slurm-ssh")
        self.folder = local_git_repo(tmp_path)

    def register(self, files: dict[str, str] | None = None) -> Project:
        for path, text in {"pixi.lock": "version: 6\n", **(files or {})}.items():
            self.write(path, text)
        git("add", "-A", cwd=self.folder)
        git("commit", "-m", "files", cwd=self.folder)
        self.project = register_project_dir(self.db, self.folder, self.user)
        return self.project

    def write(self, path: str, text: str) -> None:
        file = self.folder / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def read(self, path: str) -> str | None:
        file = self.folder / path
        return file.read_text() if file.is_file() else None

    def cluster_does(
        self, *commands: str, hold: bool = True, exit_code: int = 0
    ) -> None:
        """Set what the next run's snakemake does in its copy of the folder."""
        for marker in (self.started, self.gate, self.done):
            marker.unlink(missing_ok=True)
        gate = shlex.quote(str(self.gate))
        home = shlex.quote(str(self.tmp))
        lines = [
            f"echo run >> {shlex.quote(str(self.launches))}",
            *commands,
            f"touch {shlex.quote(str(self.started))}",
            # An interrupted test takes its directory along.
            f"while [ -d {home} ] && [ ! -e {gate} ]; do sleep 0.05; done"
            if hold
            else ":",
            f"touch {shlex.quote(str(self.done))}",
        ]
        write_fake_pixi(self.pixi, script="\n".join(lines), exit_code=exit_code)

    def queue_run(self) -> Run:
        run = Run(
            id=uuid.uuid4(),
            project_id=self.project.id,
            backend_id=self.backend.id,
            user_id=self.user.id,
            workflow=str(self.folder),
            status=RunStatus.QUEUED,
        )
        self.db.add(run)
        self.db.flush()
        queue.enqueue(self.db, "run", run.id, group_key=f"project:{self.project.id}")
        self.db.commit()
        return run

    async def execute(self, run: Run, *, adoption: bool = False) -> None:
        with contextlib.suppress(WorkflowFailedError):
            await execute_run(run.id, adoption=adoption, timing=_TIMING)

    async def held(self, run: Run) -> asyncio.Task[None]:
        """Start `run` and return once it waits at the gate."""
        task = asyncio.create_task(self.execute(run))

        def started() -> bool | None:
            if task.done():
                task.result()
                pytest.fail("the run ended before it reached the gate")
            return self.started.exists() or None

        await async_wait_for(started, timeout=30, interval=0.02)
        return task

    async def run(self, during: Callable[[], None] | None = None) -> Run:
        """Execute a new run, calling `during` while it holds at the gate."""
        run = self.queue_run()
        task = await self.held(run)
        if during is not None:
            during()
        self.gate.touch()
        await task
        return self.row(run)

    async def polled(self) -> None:
        """Return once a worker has asked the cluster for a few rounds more."""
        calls = self.shims / "calls.log"
        seen = len(calls.read_text().splitlines())
        await async_wait_for(
            lambda: len(calls.read_text().splitlines()) > seen + 20 or None,
            timeout=30,
            interval=0.02,
        )

    def on_ssh(self, script: str) -> None:
        """Run the sh `script` ahead of each ssh call."""
        ssh = self.shims / "ssh"
        shebang, rest = ssh.read_text().split("\n", 1)
        ssh.write_text(f"{shebang}\n{script}\n{rest}")

    def row(self, run: Run) -> Run:
        self.db.expire_all()
        return self.db.get(Run, run.id)

    def job(self, run: Run, kind: str = "delivery") -> Job | None:
        self.db.expire_all()
        return queue.open_job(self.db, kind, run.id)

    async def redeliver(self, run: Run) -> int:
        """Run the run's `delivery` job, as the worker does."""
        return await asyncio.to_thread(delivery_job.entry, run.id)

    def launch_count(self) -> int:
        return len(self.launches.read_text().splitlines())


@pytest.fixture
def world(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[World]:
    shims = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
    (tmp_path / "id_ed25519").touch()
    (tmp_path / "known_hosts").touch()
    entry = {
        "name": "cluster",
        "type": "slurm-ssh",
        "host": "cluster",
        "user": "u",
        "key_path": str(tmp_path / "id_ed25519"),
        "known_hosts": str(tmp_path / "known_hosts"),
        "remote_root": str(tmp_path / "remote"),
    }
    settings.backends_file_path.write_text(yaml.safe_dump({"backends": [entry]}))
    world = World(db, tmp_path, shims)
    yield world
    # The shims do not always reach a cancelled job, so let it run out.
    world.gate.touch()


def _new_process() -> None:
    """Forget what a worker process holds in memory."""
    transfer._transfer.reset()


async def _kill_worker(task: asyncio.Task[None]) -> None:
    request_stop(task)
    with pytest.raises(WorkerStopping):
        await task
    _new_process()


async def test_the_users_side_wins_over_the_runs(world: World) -> None:
    world.register(
        {
            "unchanged.txt": "base",
            "edited.txt": "base",
            "deleted.txt": "base",
            "kept_deleted.txt": "base",
        }
    )
    world.cluster_does(
        "printf run > unchanged.txt",
        "printf run > edited.txt",
        "printf run > deleted.txt",
        "printf run > both.txt",
        "rm kept_deleted.txt",
        "printf run > made.txt",
    )

    def user() -> None:
        world.write("edited.txt", "mine")
        world.write("both.txt", "mine")
        (world.folder / "deleted.txt").unlink()

    run = await world.run(user)

    assert run.status is RunStatus.COMPLETED
    assert run.transfer is RunTransfer.RSYNC
    assert run.delivery == RunDelivery.DONE
    assert run.git_sha
    assert world.read("unchanged.txt") == "run"
    assert world.read("made.txt") == "run"
    assert world.read("edited.txt") == "mine"
    assert world.read("both.txt") == "mine"
    assert world.read("deleted.txt") is None
    # The run's own deletions never reach the folder.
    assert world.read("kept_deleted.txt") == "base"
    assert sorted(run.files_not_applied) == ["both.txt", "deleted.txt", "edited.txt"]
    assert world.job(run) is None


async def test_a_branch_switch_during_the_run_brings_no_old_file_back(
    world: World,
) -> None:
    world.register()
    git("checkout", "-b", "other", cwd=world.folder)
    git("checkout", "main", cwd=world.folder)
    world.write("only_main.txt", "main")
    world.write("changed.txt", "main")
    git("add", "-A", cwd=world.folder)
    git("commit", "-m", "on main", cwd=world.folder)
    world.cluster_does("printf run > changed.txt", "printf run > made.txt")

    run = await world.run(lambda: git("checkout", "other", cwd=world.folder))

    assert run.delivery == RunDelivery.DONE
    assert world.read("only_main.txt") is None
    assert world.read("changed.txt") is None
    assert world.read("made.txt") == "run"
    assert run.files_not_applied == ["changed.txt"]


def _take_old_path(world: World, project: Project, old: Path) -> None:
    """Register another project where `project` used to sit."""
    shutil.copytree(world.folder, old, ignore=shutil.ignore_patterns(".pypsa-app"))
    assert register_project_dir(world.db, old, world.user).id != project.id


@pytest.mark.parametrize("old_path", ["free", "taken"])
async def test_a_folder_moved_during_the_run_gets_the_files_at_its_new_place(
    world: World, old_path: str
) -> None:
    project = world.register({"a.txt": "base"})
    old = world.folder
    world.cluster_does("printf run > a.txt")
    run = world.queue_run()
    task = await world.held(run)

    world.folder = old.rename(world.tmp / "moved")
    register_project_dir(world.db, world.folder, world.user)
    if old_path == "taken":
        # A monitor round in flight still holds the old path, so let it finish.
        await world.polled()
        _take_old_path(world, project, old)
    world.gate.touch()
    await task

    row = world.row(run)
    assert row.status is RunStatus.COMPLETED
    assert row.delivery == RunDelivery.DONE
    assert world.read("a.txt") == "run"
    if old_path == "taken":
        assert (old / "a.txt").read_text() == "base"
    else:
        assert not old.exists()


@pytest.mark.parametrize("job_state", ["running", "finished"])
@pytest.mark.parametrize("folder", ["in-place", "moved", "moved-and-taken"])
async def test_a_new_worker_adopts_the_run_and_delivers(
    world: World, job_state: str, folder: str
) -> None:
    project = world.register({"a.txt": "base"})
    old = world.folder
    world.cluster_does("printf run > a.txt")
    run = world.queue_run()

    await _kill_worker(await world.held(run))
    assert world.row(run).status is RunStatus.RUNNING
    if folder != "in-place":
        world.folder = old.rename(world.tmp / "moved")
        register_project_dir(world.db, world.folder, world.user)
        if folder == "moved-and-taken":
            _take_old_path(world, project, old)
        _new_process()
    if job_state == "finished":
        # The job ends while no worker watches it.
        world.gate.touch()
        await async_wait_for(
            lambda: world.done.exists() or None, timeout=30, interval=0.02
        )
    task = asyncio.create_task(world.execute(run, adoption=True))
    if job_state == "running":
        # The new worker watches the job before it ends.
        await world.polled()
        assert not world.done.exists()
    world.gate.touch()
    await task

    row = world.row(run)
    assert row.status is RunStatus.COMPLETED
    assert row.delivery == RunDelivery.DONE
    assert world.read("a.txt") == "run"
    assert world.launch_count() == 1
    if folder == "moved":
        assert not old.exists()
    if folder == "moved-and-taken":
        assert (old / "a.txt").read_text() == "base"


async def test_a_dropped_connection_while_sending_still_launches_once(
    world: World,
) -> None:
    world.register({"a.txt": "base"})
    world.cluster_does("cat a.txt > copy.txt", hold=False)
    cut = world.tmp / "cut"
    cut_rsync(world.shims, cut, 64, only="send", once=True)
    run = world.queue_run()

    await world.execute(run)

    assert not cut.exists()
    assert world.row(run).status is RunStatus.COMPLETED
    assert world.read("copy.txt") == "base"
    assert world.launch_count() == 1


async def test_a_dropped_connection_while_fetching_is_delivered_later(
    world: World,
) -> None:
    world.register()
    world.cluster_does("printf run > made.txt")
    cut = world.tmp / "cut"

    run = await world.run(lambda: cut_rsync(world.shims, cut, 64, only="fetch"))

    assert run.status is RunStatus.COMPLETED
    assert run.delivery == RunDelivery.PENDING
    assert run.delivery_note
    assert world.read("made.txt") is None
    assert world.job(run) is not None
    cut.unlink()
    assert await world.redeliver(run) == queue.Outcome.SETTLED
    row = world.row(run)
    assert row.delivery == RunDelivery.DONE
    assert row.delivery_note is None
    assert world.read("made.txt") == "run"
    assert world.launch_count() == 1
    assert world.job(run) is None


def _stop_before_saying_delivered(*args: object) -> None:
    if args[-1].delivery == RunDelivery.DONE:
        msg = "the app stopped before the run was settled"
        raise RuntimeError(msg)


async def test_the_same_delivery_twice_leaves_the_users_changes(world: World) -> None:
    world.register({"a.txt": "base", "b.txt": "base"})
    world.cluster_does("printf run > a.txt", "printf run > b.txt", hold=False)
    sa.event.listen(Run, "before_update", _stop_before_saying_delivered)
    try:
        run = await world.run()
    finally:
        sa.event.remove(Run, "before_update", _stop_before_saying_delivered)
    assert run.delivery == RunDelivery.PENDING
    assert world.read("a.txt") == "run"
    (world.folder / "a.txt").unlink()
    world.write("b.txt", "mine")

    for _ in range(2):
        assert await world.redeliver(run) == queue.Outcome.SETTLED

        row = world.row(run)
        assert row.delivery == RunDelivery.DONE
        assert row.files_not_applied == []
        assert world.read("a.txt") is None
        assert world.read("b.txt") == "mine"


async def test_a_second_run_sends_the_changed_files_and_no_others(
    world: World,
) -> None:
    world.register({"same.txt": "base", "mine.txt": "base"})
    sends = record_sends(world.shims)
    world.cluster_does("printf run > made.txt", hold=False)
    await world.run()
    assert {"same.txt", "mine.txt", "pixi.lock"} <= set().union(*sends())
    world.write("mine.txt", "edited")
    world.cluster_does(hold=False)

    run = await world.run()

    assert run.status is RunStatus.COMPLETED
    sent = set().union(*sends())
    # Besides the edit, only what the app itself wrote for the runs.
    assert {path for path in sent if not path.startswith("runs/")} == {"mine.txt"}


async def test_an_edit_during_the_send_is_in_the_runs_commit(world: World) -> None:
    world.register({"a.txt": "base"})
    world.cluster_does("cat a.txt > seen.txt", hold=False)
    once = world.tmp / "once"
    once.touch()
    edited = shlex.quote(str(world.folder / "a.txt"))
    world.on_ssh(
        f'case "$*" in *--server*) rm {once} 2>&- && printf edited > {edited} ;; esac'
    )

    run = await world.run()

    assert not once.exists()
    assert world.read("seen.txt") == "edited"
    assert git("show", f"{run.git_sha}:a.txt", cwd=world.folder) == "edited"


async def test_edits_after_the_queue_commit_go_into_one_commit(world: World) -> None:
    project = world.register({"a.txt": "base", "b.txt": "base"})
    world.cluster_does(hold=False)
    before, during = world.tmp / "before", world.tmp / "during"
    before.touch()
    during.touch()
    a = shlex.quote(str(world.folder / "a.txt"))
    b = shlex.quote(str(world.folder / "b.txt"))
    # The first ssh call comes ahead of the launch, `--server` is the send itself.
    world.on_ssh(
        f"rm {before} 2>&- && printf edited > {b}\n"
        f'case "$*" in *--server*) rm {during} 2>&- && printf edited > {a} ;; esac'
    )

    run = await world.run()

    assert not before.exists()
    assert not during.exists()
    # The history ref starts at the user's HEAD, which the app never moves.
    history = history_ref_of(project.id)
    assert git("rev-list", "--count", f"HEAD..{history}", cwd=world.folder) == "1"
    assert run.git_sha == git("rev-parse", history, cwd=world.folder)
    changed = git("show", "--name-only", "--format=", run.git_sha, cwd=world.folder)
    assert {"a.txt", "b.txt"} <= set(changed.split())
    refuse_undelivered(world.db, project)


@pytest.mark.parametrize(
    ("breaks", "reason"),
    [
        pytest.param(
            "printf x > secret.yaml && chmod 0 secret.yaml",
            "The app has no permission to read 'secret.yaml'",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file"),
            id="unreadable-file",
        ),
        pytest.param(
            "printf new > a.txt && mkdir -p .git/${APP_REF%/*} && "
            "touch .git/$APP_REF.lock",
            REASON_COMMIT_FAILED,
            id="locked-ref",
        ),
    ],
)
async def test_a_commit_refused_during_the_send_fails_the_run(
    world: World, breaks: str, reason: str
) -> None:
    project = world.register({"a.txt": "base"})
    world.cluster_does(hold=False)
    once = world.tmp / "once"
    once.touch()
    folder = shlex.quote(str(world.folder))
    world.on_ssh(
        f'case "$*" in *--server*) rm {once} 2>&- && '
        f"(cd {folder} && APP_REF={history_ref_of(project.id)} && {breaks}) ;; esac"
    )
    run = world.queue_run()

    with pytest.raises(UnprocessableError):
        await world.execute(run)

    row = world.row(run)
    assert row.status is RunStatus.FAILED
    assert row.status_reason.startswith(reason)
    assert not world.launches.exists()
    assert world.job(run) is None
    refuse_undelivered(world.db, project)
    (world.folder / "secret.yaml").unlink(missing_ok=True)
    (world.folder / f".git/{history_ref_of(project.id)}.lock").unlink(missing_ok=True)
    assert (await world.run()).status is RunStatus.COMPLETED


async def test_a_folder_that_keeps_changing_fails_the_run_with_that_reason(
    world: World,
) -> None:
    world.register({"a.txt": "base"})
    world.cluster_does(hold=False)
    world.on_ssh(f"echo more >> {shlex.quote(str(world.folder / 'a.txt'))}")
    run = world.queue_run()

    with pytest.raises(UnprocessableError):
        await world.execute(run)

    row = world.row(run)
    assert row.status is RunStatus.FAILED
    assert (
        row.status_reason == "the project folder kept changing while it was being sent"
    )
    assert not world.launches.exists()


async def test_a_converted_record_stays_off_the_cluster(world: World) -> None:
    world.register({"results/net.record/part.parquet": "converted"})
    sends = record_sends(world.shims)
    world.cluster_does(hold=False)

    run = await world.run()

    assert run.status is RunStatus.COMPLETED
    assert not [path for path in set().union(*sends()) if ".record/" in path]


async def test_an_attached_katalog_run_stays_off_the_cluster(world: World) -> None:
    world.register()
    world.write("katalog/alpha/networks/solved.nc", "attached")
    world.write("data/katalog/own.txt", "mine")
    sends = record_sends(world.shims)
    world.cluster_does(hold=False)

    run = await world.run()

    assert run.status is RunStatus.COMPLETED
    sent = set().union(*sends())
    assert "data/katalog/own.txt" in sent
    assert not [path for path in sent if path.startswith("katalog/")]


async def test_a_run_whose_folder_goes_before_the_launch_settles_later(
    world: World,
) -> None:
    project = world.register()
    ssh = world.shims / "ssh"
    script = ssh.read_text()
    ssh.write_text(f"#!/bin/sh\nmv {world.folder} {world.tmp}/away 2>&-\nexit 255\n")
    run = world.queue_run()
    with pytest.raises(DomainError):
        await world.execute(run)
    assert world.row(run).delivery == RunDelivery.PENDING

    (world.tmp / "away").rename(world.folder)
    ssh.write_text(script)
    await asyncio.to_thread(stop.entry, run.id)

    assert await world.redeliver(run) == queue.Outcome.SETTLED
    assert world.row(run).delivery == RunDelivery.NONE
    refuse_undelivered(world.db, project)


def _store_size() -> int:
    root = local_store().root
    return sum(p.lstat().st_size for p in root.rglob("*") if not p.is_dir())


async def test_a_later_run_can_rebuild_a_cached_output(world: World) -> None:
    world.register()
    blob = world.remote / ".cache" / "objects" / "ab" / ("ab" + "0" * 62)
    obj = shlex.quote(str(blob))
    world.cluster_does(
        f"mkdir -p {shlex.quote(str(blob.parent))} results",
        f"printf cached > {obj}",
        f"chmod 444 {obj}",
        f"ln -s {obj} results/shared.txt",
    )
    await world.run()
    assert world.read("results/shared.txt") == "cached"

    # A mirror without the link, so the folder's file is what gets sent.
    [link] = world.remote.rglob("results/shared.txt")
    link.unlink()
    # As snakemake, which refuses to overwrite a write-protected output.
    world.cluster_does("[ -w results/shared.txt ] && printf new > results/shared.txt")
    run = await world.run()

    assert run.status is RunStatus.COMPLETED
    assert world.read("results/shared.txt") == "new"


async def test_three_runs_leave_the_local_store_the_same_size(world: World) -> None:
    world.register({"a.txt": "base"})
    sizes = []
    for number in range(3):
        world.cluster_does(f"printf run{number} > a.txt", hold=False)
        run = await world.run()
        assert run.delivery == RunDelivery.DONE
        assert world.read("a.txt") == f"run{number}"
        sizes.append(_store_size())

    assert sizes == [sizes[0]] * 3


async def test_a_removed_folder_leaves_delivery_pending(world: World) -> None:
    project = world.register()
    world.cluster_does("printf run > made.txt")

    run = await world.run(lambda: shutil.rmtree(world.folder))

    assert run.status is RunStatus.COMPLETED
    assert run.delivery == RunDelivery.PENDING
    assert run.delivery_note == delivery.FOLDER_MISSING
    assert world.job(run) is not None
    assert await world.redeliver(run) == queue.Outcome.FAILED
    assert not world.folder.exists()
    require_workdir_writable(world.db, project)
    with pytest.raises(DeliveryPendingError) as refused:
        refuse_undelivered(world.db, project)
    assert delivery.FOLDER_MISSING.rstrip(".") in refused.value.detail
    assert str(world.folder) not in refused.value.detail


async def test_opening_a_moved_folder_wakes_its_waiting_delivery(
    world: World,
) -> None:
    project = world.register()
    old = world.folder
    new = world.tmp / "moved"
    world.cluster_does("printf run > made.txt")
    run = await world.run(lambda: old.rename(new))
    assert run.delivery == RunDelivery.PENDING
    assert not old.exists()
    job = world.job(run)
    job.run_after = sa.func.datetime("now", "+1 day")
    world.db.commit()
    held_back = world.job(run).run_after

    world.folder = new
    register_project_dir(world.db, new, world.user)

    assert world.job(run).run_after < held_back
    _new_process()
    assert await world.redeliver(run) == queue.Outcome.SETTLED
    assert world.row(run).delivery == RunDelivery.DONE
    assert world.read("made.txt") == "run"
    assert not old.exists()
    refuse_undelivered(world.db, project)


async def test_a_failed_run_delivers_too(world: World) -> None:
    world.register()
    world.cluster_does("printf run > made.txt", hold=False, exit_code=1)
    run = world.queue_run()

    await world.execute(run)

    row = world.row(run)
    assert row.status is RunStatus.FAILED
    assert row.delivery == RunDelivery.DONE
    assert world.read("made.txt") == "run"


async def test_a_cancelled_run_delivers_too(world: World) -> None:
    project = world.register()
    world.cluster_does("printf run > made.txt")
    run = world.queue_run()
    task = await world.held(run)

    world.job(run, "run").cancel_requested = True
    world.db.commit()
    await task

    row = world.row(run)
    assert row.status is RunStatus.CANCELLED
    assert row.delivery == RunDelivery.DONE
    assert world.read("made.txt") == "run"
    refuse_undelivered(world.db, project)


async def test_a_run_cancelled_while_no_worker_watches_delivers_after_the_stop(
    world: World,
) -> None:
    project = world.register()
    world.cluster_does("printf run > made.txt")
    run = world.queue_run()
    await _kill_worker(await world.held(run))

    # The app is closed, so nobody holds the job.
    job = world.job(run, "run")
    job.claimed_by = job.lease_until = None
    world.db.commit()
    control.cancel_run(world.db, editor_access(project, world.user), world.row(run))

    assert world.row(run).status is RunStatus.CANCELLED
    with pytest.raises(DeliveryPendingError):
        refuse_undelivered(world.db, project)
    # Not while the job may still write.
    assert await world.redeliver(run) == queue.Outcome.FAILED
    await asyncio.to_thread(stop.entry, run.id)
    assert await world.redeliver(run) == queue.Outcome.SETTLED
    assert world.row(run).delivery == RunDelivery.DONE
    assert world.read("made.txt") == "run"


async def test_a_run_whose_cancel_is_unconfirmed_delivers_after_the_stop(
    world: World,
) -> None:
    project = world.register()
    where = world.tmp / "mirror"
    world.cluster_does("printf partial > made.txt", f"pwd > {shlex.quote(str(where))}")
    run = world.queue_run()
    task = await world.held(run)

    fail = world.shims / "squeue.fail"
    fail.touch()
    world.job(run, "run").cancel_requested = True
    world.db.commit()
    await task

    row = world.row(run)
    assert row.status is RunStatus.CANCELLED
    assert row.delivery == RunDelivery.PENDING
    assert world.read("made.txt") is None
    with pytest.raises(DeliveryPendingError):
        refuse_undelivered(world.db, project)
    assert await world.redeliver(run) == queue.Outcome.FAILED
    assert world.read("made.txt") is None
    job = world.job(run)
    job.run_after = sa.func.datetime("now", "+1 day")
    world.db.commit()
    held_back = world.job(run).run_after

    # The last write of the job, which outlived the cancel.
    mirror = Path(where.read_text().strip())
    await asyncio.to_thread((mirror / "made.txt").write_text, "final")
    fail.unlink()
    assert await asyncio.to_thread(stop.entry, run.id) == queue.Outcome.SETTLED
    assert world.job(run).run_after < held_back
    assert await world.redeliver(run) == queue.Outcome.SETTLED
    assert world.row(run).delivery == RunDelivery.DONE
    assert world.read("made.txt") == "final"
    refuse_undelivered(world.db, project)


@pytest.mark.parametrize("failure", ["send", "unreachable"])
async def test_a_run_that_failed_before_anything_was_sent_has_nothing_to_deliver(
    world: World, failure: str
) -> None:
    project = world.register()
    world.cluster_does("printf run > made.txt", hold=False)
    ssh = world.shims / "ssh"
    script = ssh.read_text()
    cut = world.tmp / "cut"
    if failure == "send":
        cut_rsync(world.shims, cut, 64, only="send")
    else:
        ssh.write_text("#!/bin/sh\nexit 255\n")
    run = world.queue_run()

    with pytest.raises(UnavailableError):
        await world.execute(run)

    row = world.row(run)
    assert row.status in (RunStatus.FAILED, RunStatus.CRASHED)
    assert row.delivery == RunDelivery.NONE
    assert row.delivery_note is None
    assert world.job(run) is None
    refuse_undelivered(world.db, project)
    if failure == "send":
        cut.unlink()
    else:
        ssh.write_text(script)
    assert (await world.run()).delivery == RunDelivery.DONE
    assert world.read("made.txt") == "run"


async def test_a_launch_that_fails_after_the_send_still_delivers(
    world: World,
) -> None:
    world.register()
    world.cluster_does(hold=False)
    ssh = world.shims / "ssh"
    # As a job that wrote before the reply to its submission got lost.
    lost = 'case "$cmd" in *"setsid -f bash"*) eval "${cmd%%&&*}"; '
    lost += "printf run > made.txt; exit 1 ;; esac"
    ssh.write_text(ssh.read_text().replace("exec bash -c", f"{lost}\nexec bash -c"))
    run = world.queue_run()

    with pytest.raises(UnavailableError):
        await world.execute(run)

    row = world.row(run)
    assert row.status is RunStatus.FAILED
    assert row.delivery == RunDelivery.DONE
    assert world.read("made.txt") == "run"


async def test_a_started_run_whose_send_record_vanished_says_so(
    world: World,
) -> None:
    world.register()
    world.cluster_does("printf run > made.txt")
    run = world.queue_run()
    task = await world.held(run)

    (world.folder / ".pypsa-app" / "runs" / str(run.id) / "sent.json").unlink()
    world.gate.touch()
    await task

    row = world.row(run)
    assert row.delivery == RunDelivery.NONE
    assert "the record of what was sent is gone" in row.delivery_note
    assert world.read("made.txt") is None


def _linked_worktree(world: World) -> None:
    """Make the world's folder a linked worktree of its repository, registered."""
    world.folder = add_worktree(world.folder, world.tmp / "worktree")


async def test_a_local_run_in_a_linked_worktree_keeps_its_commit(
    world: World,
) -> None:
    _linked_worktree(world)
    project = world.register()
    (world.tmp / "local-pixi").mkdir()
    pixi = write_fake_pixi(world.tmp / "local-pixi", script="printf run > made.txt")
    settings_override(runs={"pixi_path": str(pixi)})
    access = editor_access(project, world.user)
    backend, workflow = resolve_run_target(
        world.db, access=access, backend_name=add_backend(world.db).name
    )
    dot_git = (world.folder / ".git").read_bytes()

    run = await dispatch_run(
        world.db,
        access=access,
        backend=backend,
        params=RunCreateParams(workflow=workflow),
    )
    await world.execute(run)
    run = world.row(run)

    assert run.status is RunStatus.COMPLETED, run.status_reason
    assert world.read("made.txt") == "run"
    assert run.git_sha
    assert git("cat-file", "-t", run.git_sha, cwd=world.folder) == "commit"
    assert (world.folder / ".git").read_bytes() == dot_git


async def test_a_linked_worktrees_git_file_stays_off_the_cluster(
    world: World,
) -> None:
    _linked_worktree(world)
    world.register()
    dot_git = (world.folder / ".git").read_bytes()
    world.cluster_does("test ! -e .git", "printf run > made.txt")

    run = await world.run()

    assert run.status is RunStatus.COMPLETED, run.status_reason
    assert run.transfer is RunTransfer.RSYNC
    assert world.read("made.txt") == "run"
    assert (world.folder / ".git").read_bytes() == dot_git
    assert not list(world.remote.rglob(".git"))
