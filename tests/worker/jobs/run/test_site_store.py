"""A bucket-backed cluster run: the site step proposes, the hub never collects."""

from __future__ import annotations

import asyncio
import shutil
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import Outcome
from pypsa_app.backend.models import Job, Project, Run, RunStatus, StorePublishRequest
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs.console import console_text
from pypsa_app.backend.services.runs.status import REASON_WORKDIR_UNAVAILABLE
from pypsa_app.backend.services.store.snapshots import current_files
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs.archive_log import entry as archive_entry
from runner._models import JobStatusResponse
from tests.support import s3
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.study import study_of
from tests.support.workdir import put_file
from tests.worker.jobs.run.helpers import _backend, _execute, _queued_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket

EXITED = JobStatusResponse(job_id="x", state="exited", exit_code=0)


@pytest.fixture
def local_world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    yield from ((db, project, b) for b in hub_bucket(monkeypatch))


@pytest.fixture
def world(local_world) -> tuple[Session, Project, Bucket]:
    settings_override(mode="server")
    return local_world


def _cluster(db: Session, project: Project, state: object = "none", **run: object):
    fake = install_fake_backend(FakeComputeBackend([EXITED], shares_storage=False))
    fake.proposal_state = state
    return fake, _queued_run(db, project, _backend(db), **run)


def _proposal_jobs(db: Session, run: Run, kind: str = "proposal") -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(
            sa.select(Job).where(
                Job.kind == kind, Job.ref_id == run.id, Job.done_at.is_(None)
            )
        )
    )


async def test_store_mode_finalize_delivers_the_proposal(
    world,
) -> None:
    db, project, _bkt = world
    fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    assert [p[0] for p in fake.proposals] == [str(run.id)]
    assert fake.created[0][1].site_store is not None
    assert fake.created[0][1].site_store.project_id == str(project.id)
    assert fake.created[0][1].site_store.exclude == settings.store.exclude_patterns


async def test_a_delivered_proposal_settles_the_run(world) -> None:
    db, project, _bkt = world
    _fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert _proposal_jobs(db, run) == []
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 0
    assert not db.scalars(
        sa.select(Job).where(Job.kind == "publish", Job.done_at.is_(None))
    ).all()


async def test_a_delivered_proposal_whose_sync_is_held_leaves_a_job(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.publish_project(project.id)
    put_file(project, "results/out.csv", b"1\n")
    hub.publish_project(project.id)
    workdir = project_dir(project)
    (workdir / "results/out.csv").unlink()
    hub._write_marker(workdir, 1)
    _queued_run(db, project, _backend(db))  # the older live run holds the sync
    _fake, run = _cluster(db, project, "delivered", study_id=study_of(db, project).id)
    run.published = True  # as the hub marks a delivered proposal
    db.commit()

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.published) == (RunStatus.COMPLETED, True)
    assert len(_proposal_jobs(db, run)) == 1
    assert hub._marker_version(workdir) == 1
    # The `proposal` job settles the study once the sync frees.
    assert _proposal_jobs(db, run, "settle") == []


async def test_a_pending_proposal_leaves_the_run_unpublished_with_a_job(world) -> None:
    db, project, _bkt = world
    _fake, run = _cluster(db, project, "pending")

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.published) == (RunStatus.COMPLETED, False)
    assert len(_proposal_jobs(db, run)) == 1


@pytest.mark.parametrize(("state", "settles"), [("pending", 0), ("delivered", 1)])
async def test_a_study_run_settles_only_once_its_proposal_is_delivered(
    world, state: str, settles: int
) -> None:
    db, project, _bkt = world
    study_id = study_of(db, project).id
    _fake, run = _cluster(db, project, state, study_id=study_id)

    await _execute(run)

    assert len(_proposal_jobs(db, run, "settle")) == settles


async def test_a_delivery_error_counts_as_pending(world) -> None:
    db, project, _bkt = world
    _fake, run = _cluster(db, project, RuntimeError("ssh down"))

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).published is False
    assert len(_proposal_jobs(db, run)) == 1


def test_pending_hub_requests_are_published_before_launch(world) -> None:
    db, project, _bkt = world
    put_file(project, "uploads/in.csv", b"1\n")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    fake, run = _cluster(db, project)
    published_at_create: list[bool] = []
    real_create = fake.create

    async def create(job_id, spec):
        published_at_create.append("uploads/in.csv" in current_files(db, project.id))
        return await real_create(job_id, spec)

    fake.create = create

    run_job.entry(run.id)

    assert published_at_create == [True]
    db.expire_all()
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 0


async def test_a_failed_pre_launch_publish_fails_the_run(world) -> None:
    db, project, bkt = world
    fake, run = _cluster(db, project)
    s3.drop_bucket(bkt)

    run_job.entry(run.id)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_WORKDIR_UNAVAILABLE
    assert fake.created == []


@pytest.fixture
def local_hub(store_env) -> tuple[Session, Project]:
    db, _user, project = store_env
    return db, project


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_a_local_cluster_run_couriers_over_ssh(local_hub) -> None:
    db, project = local_hub
    project.model_id = "pypsa-eur"
    db.commit()
    fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    site_store = fake.created[0][1].site_store
    assert site_store is not None
    assert site_store.courier == "ssh"
    assert site_store.retrieved


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_local_run_publishes_before_launch(local_hub) -> None:
    db, project = local_hub
    put_file(project, "uploads/first.csv", b"1\n")
    hub.publish_project(project.id)
    put_file(project, "uploads/in.csv", b"1\n")
    fake, run = _cluster(db, project)
    published_at_create: list[bool] = []
    real_create = fake.create

    async def create(job_id, spec):
        db.expire_all()
        published_at_create.append("uploads/in.csv" in current_files(db, project.id))
        return await real_create(job_id, spec)

    fake.create = create

    run_job.entry(run.id)

    assert published_at_create == [True]


async def test_a_server_run_couriers_over_the_bucket(world) -> None:
    db, project, _bkt = world
    fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    assert fake.created[0][1].site_store.courier == "bucket"


async def test_a_refused_pull_leaves_the_run_unpublished_with_a_proposal_job(
    store_env,
) -> None:
    from tests.support.fakes.compute import FakePullMirror

    db, _user, project = store_env
    fake, run = _cluster(db, project)
    fake.pull_mirror = FakePullMirror(
        {
            "project_id": str(project.id),
            "run_id": str(run.id),
            "base_version": 0,
            "bundle_hash": None,
            "refs_digest": "a" * 64,
            "origin_url": None,
            "pinned_ref": None,
            "files": [{"path": "a.txt", "hash": "c" * 64, "size": 1}],
            "blobs": [],
        }
    )

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.published) == (RunStatus.COMPLETED, False)
    assert len(_proposal_jobs(db, run)) == 1


async def test_the_archive_job_keeps_the_console_log_in_the_bucket(world) -> None:
    db, project, bkt = world
    install_fake_backend(
        FakeComputeBackend([EXITED], console=["hello\nworld\n"], shares_storage=False)
    )
    run = _queued_run(db, project, _backend(db))

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).log_hash is None
    # The monitor drained the console, so the job finds nothing past the local file.
    fake = FakeComputeBackend([EXITED], console=[""], shares_storage=False)
    await fake.status("job", "workdir")  # the job has exited, so its tail says so
    install_fake_backend(fake)
    assert await asyncio.to_thread(archive_entry, run.id) == Outcome.SETTLED
    db.expire_all()
    digest = db.get(Run, run.id).log_hash
    assert digest is not None
    assert bkt.head_blob(digest) == len(b"hello\nworld\n")
    shutil.rmtree(settings.runs_path / str(run.id), ignore_errors=True)
    assert b"".join([c async for c in console_text(run.id)]) == b"hello\nworld\n"


async def test_a_failing_bucket_leaves_the_run_settled_and_the_job_open(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, bkt = world
    install_fake_backend(
        FakeComputeBackend([EXITED], console=["x\n"], shares_storage=False)
    )
    run = _queued_run(db, project, _backend(db))

    def boom(*_a: object, **_k: object) -> None:
        msg = "bucket down"
        raise RuntimeError(msg)

    monkeypatch.setattr(bkt, "head_blob", boom)
    await _execute(run)

    assert await asyncio.to_thread(archive_entry, run.id) == Outcome.FAILED

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.log_hash is None
    assert queue.open_job(db, "archive_log", run.id) is not None
