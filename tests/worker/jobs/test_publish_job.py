"""The `publish` job: a run's end, an outage, coalescing and a mid-publish request."""

from __future__ import annotations

import os
import re
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import DeliveryPendingError, NotFoundError
from pypsa_app.backend.jobs.liveness import current_instance_id
from pypsa_app.backend.jobs.queue import Outcome, claim_job, fail, snooze
from pypsa_app.backend.models import (
    Job,
    ProjectRole,
    Run,
    RunDelivery,
    RunStatus,
    StorePublishRequest,
    User,
)
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    _insert_run,
    resolve_run_target,
)
from pypsa_app.backend.services.store.snapshots import read_snapshot
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import publish as job
from runner._models import JobStatusResponse
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import current_files, hub_bucket
from tests.support.users import editor_access
from tests.support.workdir import put_file
from tests.worker.jobs.run.helpers import _backend, _execute, _queued_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket
    from pypsa_app.backend.models import Project


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    yield from ((db, project, b) for b in hub_bucket(monkeypatch))


def _job(db: Session, project: Project) -> Job:
    db.expire_all()
    return db.scalars(
        sa.select(Job).where(Job.kind == "publish", Job.ref_id == project.id)
    ).one()


def _run_ends(db: Session, project: Project) -> Run:
    run = _queued_run(db, project, _backend(db), user_id=_user(db).id)
    install_fake_backend(
        FakeComputeBackend([JobStatusResponse(job_id="x", state="exited", exit_code=0)])
    )
    return run


def test_the_job_logs_the_conflicts_and_skipped_paths_of_a_publish(
    world, caplog: pytest.LogCaptureFixture
) -> None:
    db, project, _bkt = world
    put_file(project, "a.csv", b"1\n")
    assert hub.publish_project(project.id).version == 1
    put_file(project, "a.csv", b"2\n")
    assert hub.publish_project(project.id).version == 2
    # The workdir still sits on v1 while the hub moved a.csv on to v2.
    workdir = project_dir(project)
    hub._write_marker(workdir, 1)
    put_file(project, "a.csv", b"3\n")
    os.mkfifo(workdir / "fifo")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    with caplog.at_level("WARNING", logger=job.logger.name):
        assert job.entry(project.id) == Outcome.SETTLED

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert str(project.id) in text
    assert "a.csv" in text
    assert "fifo" in text
    assert "special" in text


def test_the_job_bounds_the_conflicts_and_skipped_paths_it_names(
    world, caplog: pytest.LogCaptureFixture
) -> None:
    db, project, _bkt = world
    names = [f"c{i}.csv" for i in range(7)]
    for version, content in enumerate((b"1\n", b"2\n"), start=1):
        for name in names:
            put_file(project, name, content)
        assert hub.publish_project(project.id).version == version
    # The workdir still sits on v1 while the hub moved every file on to v2.
    workdir = project_dir(project)
    hub._write_marker(workdir, 1)
    for name in names:
        put_file(project, name, b"3\n")
    for i in range(8):
        os.mkfifo(workdir / f"fifo{i}")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    with caplog.at_level("WARNING", logger=job.logger.name):
        assert job.entry(project.id) == Outcome.SETTLED

    conflicts, skipped = (
        r.getMessage() for r in caplog.records if r.name == job.logger.name
    )
    assert str(project.id) in conflicts
    assert "7 path(s)" in conflicts
    assert sum(name in conflicts for name in names) == 5
    assert conflicts.endswith(", ... (+2 more)")
    assert str(project.id) in skipped
    assert "8 path(s)" in skipped
    assert len(re.findall(r"fifo\d \([^)]*special[^)]*\)", skipped)) == 5
    assert skipped.endswith(", ... (+3 more)")


def _outage(monkeypatch: pytest.MonkeyPatch, bkt: Bucket) -> dict[str, bool]:
    """Make the bucket raise while `state["down"]` is set."""
    state = {"down": True}
    cls = type(bkt)
    for name in ("head", "head_blob", "presign_put", "put_bytes"):
        real = getattr(cls, name)

        def wrapped(self, *args, _real=real, **kwargs):
            if state["down"]:
                msg = "the bucket is down"
                raise BucketUnavailableError(msg)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, wrapped)
    return state


async def test_an_unreachable_bucket_keeps_the_run_and_blocks_the_next_until_it_lands(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, bkt = world
    put_file(project, "results/out.csv", b"1,2\n")
    run = _run_ends(db, project)
    state = _outage(monkeypatch, bkt)
    await _execute(run)
    db.rollback()
    assert (
        claim_job(db, kinds=("publish",), claimed_by=current_instance_id()) is not None
    )

    assert job.entry(project.id) == Outcome.FAILED

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.delivery) == (RunStatus.COMPLETED, RunDelivery.PENDING)
    assert _job(db, project).done_at is None
    with pytest.raises(DeliveryPendingError) as err:
        resolve_run_target(
            db,
            access=Access(user=_user(db), project=project, role=ProjectRole.OWNER),
        )
    assert err.value.extras() == {"run_id": str(run.id)}

    state["down"] = False
    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).delivery == RunDelivery.DONE
    assert read_snapshot(db, project.id, None).run_id == run.id
    assert "results/out.csv" in current_files(db, project.id)
    assert _job(db, project).done_at is not None


def test_the_insert_refuses_an_unpublished_run_under_the_project_lock(world) -> None:
    db, project, _bkt = world
    backend = _backend(db)
    earlier = _queued_run(db, project, backend, user_id=_user(db).id)
    earlier.delivery = RunDelivery.PENDING
    db.commit()

    with pytest.raises(DeliveryPendingError) as err:
        _insert_run(
            db,
            user=_user(db),
            project=project,
            backend=backend,
            params=RunCreateParams(workflow="w"),
            run_id=uuid.uuid4(),
            inputs=[],
            config_snapshot=None,
            record_snapshot="id: x\n",
            keep=[],
            git_sha=None,
        )

    assert err.value.extras() == {"run_id": str(earlier.id)}
    assert db.scalar(sa.select(sa.func.count(Run.id))) == 1


def _publish_claim(db: Session):
    db.rollback()
    return claim_job(db, kinds=("publish",), claimed_by=current_instance_id())


def test_a_live_run_snoozes_the_job_and_lets_the_queued_run_be_claimed(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    run = _queued_run(db, project, _backend(db))
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert _publish_claim(db) is not None

    assert job.entry(project.id) == Outcome.SNOOZE
    db.rollback()
    assert snooze(db, _job(db, project).id, current_instance_id())

    row = _job(db, project)
    assert (row.done_at, row.claimed_by, row.attempts) == (None, None, 0)
    assert _open_requests(db) == 1
    assert read_or_none(db, project) is None
    db.rollback()
    got = claim_job(db, kinds=("run",), claimed_by=uuid.uuid4())
    assert got is not None
    assert got.ref_id == run.id


def test_a_cancelled_queued_run_does_not_strand_the_pending_request(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    run = _queued_run(db, project, _backend(db))
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert _publish_claim(db) is not None
    assert job.entry(project.id) == Outcome.SNOOZE
    db.rollback()
    assert snooze(db, _job(db, project).id, current_instance_id())

    outcome = control.cancel_run(db, editor_access(project), db.get(Run, run.id))
    assert outcome is not None
    db.execute(
        sa.update(Job)
        .where(Job.kind == "publish")
        .values(run_after=db_now(timedelta(seconds=-1)))
    )
    db.commit()

    assert _publish_claim(db) is not None
    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    assert _open_requests(db) == 0
    assert read_snapshot(db, project.id, None).version == 1
    assert _job(db, project).done_at is not None


def test_a_failed_attempt_is_not_claimable_until_its_backoff_has_passed(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, bkt = world
    put_file(project, "a.txt", b"a")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    state = _outage(monkeypatch, bkt)
    assert _publish_claim(db) is not None

    assert job.entry(project.id) == Outcome.FAILED
    db.rollback()
    assert fail(db, _job(db, project).id, current_instance_id())

    row = _job(db, project)
    assert row.claimed_by is None
    delay = (row.run_after - db.scalar(sa.select(db_now()))).total_seconds()
    assert 25 < delay <= 34
    db.rollback()
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is None
    other = _backend(db)
    run = _queued_run(db, project, other)
    db.rollback()
    got = claim_job(db, kinds=("run",), claimed_by=uuid.uuid4())
    assert got is not None
    assert got.ref_id == run.id
    db.execute(sa.delete(Job).where(Job.kind == "run"))
    db.commit()
    state["down"] = False
    db.execute(
        sa.update(Job)
        .where(Job.kind == "publish")
        .values(run_after=db_now(timedelta(seconds=-30)))
    )
    db.commit()
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is not None


def test_a_second_loop_publishes_a_request_that_arrives_mid_publish(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    real = hub.publish
    calls: list[int] = []

    def with_arrival(*args, **kwargs):
        calls.append(1)
        got = real(*args, **kwargs)
        if len(calls) == 1:
            put_file(project, "b.txt", b"b")
            with new_session() as other:
                hub.request_publish(other, project.id, cause="upload")
                other.commit()
        return got

    monkeypatch.setattr(hub, "publish", with_arrival)

    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    snap = read_snapshot(db, project.id, None)
    assert (len(calls), snap.version, snap.cause) == (2, 2, "upload")
    assert sorted(f.path for f in snap.files) == ["a.txt", "b.txt"]
    assert _job(db, project).done_at is not None
    assert _open_requests(db) == 0


def test_a_request_after_the_job_closed_opens_a_new_one(world) -> None:
    db, project, _bkt = world
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    job.entry(project.id)

    hub.request_publish(db, project.id, cause="write")
    db.commit()

    db.expire_all()
    open_jobs = db.scalars(
        sa.select(Job).where(Job.kind == "publish", Job.done_at.is_(None))
    ).all()
    assert len(open_jobs) == 1
    db.rollback()
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is not None


def _open_requests(db: Session) -> int:
    return db.scalar(sa.select(sa.func.count(StorePublishRequest.id)))


def read_or_none(db: Session, project: Project):
    try:
        return read_snapshot(db, project.id, None)
    except NotFoundError:
        return None


def _user(db: Session) -> User:
    return db.scalars(sa.select(User)).one()


def test_a_request_wakes_a_job_waiting_out_its_backoff(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert _publish_claim(db) is not None
    db.rollback()
    assert fail(db, _job(db, project).id, current_instance_id())
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is None

    hub.request_publish(db, project.id, cause="write")
    db.commit()

    got = claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4())
    assert got is not None
    assert got.attempts == 2
