import hashlib
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ForbiddenError, UnprocessableError
from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.schemas.store import SnapshotFile, SnapshotPublish
from pypsa_app.backend.services.store.snapshots import (
    commit_proposal,
    snapshot_by_version,
)
from pypsa_app.backend.services.store.tier import DiskTier
from runner.contentstore import DirectoryStore
from tests.support.agent_monitors import add_run


@pytest.fixture
def project(engine_db: Session) -> Project:
    p = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    engine_db.add(p)
    engine_db.commit()
    return p


@pytest.fixture
def store(tmp_path: Path) -> DirectoryStore:
    return DirectoryStore(tmp_path / "tier")


def _put(store: DirectoryStore, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = store.local_path(digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest


def _body(files: list[SnapshotFile], bundle_hash: str | None = None) -> SnapshotPublish:
    return SnapshotPublish(
        base_version=0,
        bundle_hash=bundle_hash,
        refs_digest="a" * 64,
        cause="upload",
        files=files,
    )


def test_a_commit_writes_the_version_and_index_into_the_disk_tier(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    digest = _put(store, b"hello")
    body = _body([SnapshotFile(path="a.txt", hash=digest, size=5)])

    done = commit_proposal(
        engine_db,
        DiskTier(store),
        project.id,
        body,
        caller_run_id=None,
        acknowledge=False,
    )

    assert done.version == 1
    index = store.root / "projects" / str(project.id) / "snapshots" / "0000000001.json"
    assert index.is_file()


def test_a_missing_blob_is_unprocessable_and_names_the_path(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    body = _body([SnapshotFile(path="gone.txt", hash="b" * 64, size=3)])

    with pytest.raises(UnprocessableError, match=r"gone\.txt"):
        commit_proposal(
            engine_db,
            DiskTier(store),
            project.id,
            body,
            caller_run_id=None,
            acknowledge=False,
        )


def test_a_site_held_blob_of_the_stated_size_passes(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    body = _body([SnapshotFile(path="big.nc", hash="c" * 64, size=9)])

    done = commit_proposal(
        engine_db,
        DiskTier(store),
        project.id,
        body,
        caller_run_id=None,
        acknowledge=False,
        site_held={"c" * 64: 9},
    )

    assert done.version == 1


def test_a_site_held_blob_of_another_size_fails(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    body = _body([SnapshotFile(path="big.nc", hash="c" * 64, size=9)])

    with pytest.raises(UnprocessableError, match=r"big\.nc"):
        commit_proposal(
            engine_db,
            DiskTier(store),
            project.id,
            body,
            caller_run_id=None,
            acknowledge=False,
            site_held={"c" * 64: 8},
        )


def test_a_missing_bundle_blob_fails(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    body = _body([], bundle_hash="d" * 64)

    with pytest.raises(UnprocessableError, match="bundle"):
        commit_proposal(
            engine_db,
            DiskTier(store),
            project.id,
            body,
            caller_run_id=None,
            acknowledge=False,
        )


def test_a_late_proposal_keeps_an_earlier_runs_cluster_only_retrieved_row(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    tier = DiskTier(store)
    config = SnapshotFile(path="config.yaml", hash=_put(store, b"cfg"), size=3)
    commit_proposal(
        engine_db,
        tier,
        project.id,
        _body([config]),
        caller_run_id=None,
        acknowledge=False,
    )
    retrieved = SnapshotFile(path="data/cutout.nc", hash="c" * 64, size=9)
    first = _body([config, retrieved])
    first.base_version = 1
    commit_proposal(
        engine_db,
        tier,
        project.id,
        first,
        caller_run_id=None,
        acknowledge=False,
        site_held={"c" * 64: 9},
    )
    out = SnapshotFile(path="results/out.txt", hash=_put(store, b"out"), size=3)
    late = _body([config, out])
    late.base_version = 1

    done = commit_proposal(
        engine_db,
        tier,
        project.id,
        late,
        caller_run_id=None,
        acknowledge=False,
        site_held={},
    )

    assert done.version == 3


def test_a_run_cannot_commit_a_proposal_into_another_project(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    target = Project(name=f"b-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    engine_db.add(target)
    engine_db.commit()
    run = add_run(engine_db, project=project)
    run.published = False
    engine_db.commit()
    body = SnapshotPublish(
        base_version=0, refs_digest="a" * 64, run_id=run.id, cause="run", files=[]
    )

    with pytest.raises(ForbiddenError, match="another project"):
        commit_proposal(
            engine_db,
            DiskTier(store),
            target.id,
            body,
            caller_run_id=run.id,
            acknowledge=True,
        )


def _pending_run(engine_db: Session, project: Project) -> uuid.UUID:
    run = add_run(engine_db, project=project)
    run.published = False
    engine_db.commit()
    return run.id


def test_a_commit_without_acknowledge_attributes_but_leaves_the_run_unpublished(
    engine_db: Session, project: Project, store: DirectoryStore
) -> None:
    run_id = _pending_run(engine_db, project)
    body = SnapshotPublish(
        base_version=0, refs_digest="a" * 64, run_id=run_id, cause="run", files=[]
    )

    first = commit_proposal(
        engine_db,
        DiskTier(store),
        project.id,
        body,
        caller_run_id=None,
        acknowledge=False,
    )
    replay = commit_proposal(
        engine_db,
        DiskTier(store),
        project.id,
        body,
        caller_run_id=None,
        acknowledge=False,
    )

    assert (first.written, replay.written) == (True, False)
    engine_db.expire_all()
    assert engine_db.get(Run, run_id).published is False
    snapshot = snapshot_by_version(engine_db, project.id, 1)
    assert snapshot is not None
    assert snapshot.run_id == run_id
