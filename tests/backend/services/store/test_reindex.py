"""`reindex` rebuilds pointers and snapshots from the bucket's index objects."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import boto3
import pytest
from click.testing import CliRunner
from moto import mock_aws
from sqlalchemy import delete, select

from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.models import (
    Project,
    SnapshotCause,
    SnapshotEntryKind,
    StoreName,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreSnapshotEntry,
    StoreTier,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.store import access, index
from pypsa_app.backend.services.store.reindex import reindex
from pypsa_app.cli import main
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

H = "a" * 64
H2 = "b" * 64


@pytest.fixture
def bkt(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    settings_override(mode="server")
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="store")
        b = Bucket(
            endpoint=None,
            name="store",
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )
        monkeypatch.setattr(access, "bucket", lambda: b)
        yield b


def _project(db: Session) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
    db.add(project)
    db.commit()
    return project


def _snapshot(
    db: Session, bkt: Bucket, project: Project, version: int, path: str
) -> None:
    created = utcnow() - timedelta(days=version)
    snap = StoreSnapshot(
        project_id=project.id,
        version=version,
        base_version=version - 1,
        bundle_hash=H2,
        origin_url="https://example.org/r.git",
        cause=SnapshotCause.RUN,
        message_id=uuid.uuid4(),
        created_at=created,
    )
    db.add(snap)
    db.flush()
    db.add(
        StorePointer(
            tier=StoreTier.PUBLIC,
            namespace=StoreNamespace.SNAPSHOT,
            snapshot_id=snap.id,
            key=path,
            hash=H,
            size=3,
            mtime_ns=5,
            mode=0o644,
        )
    )
    db.add_all(
        [
            StoreSnapshotEntry(
                snapshot_id=snap.id,
                path="empty",
                kind=SnapshotEntryKind.DIR,
                mode=0o755,
            ),
            StoreSnapshotEntry(
                snapshot_id=snap.id,
                path="link",
                kind=SnapshotEntryKind.LINK,
                target=path,
                mtime_ns=7,
            ),
        ]
    )
    project.snapshot_version = version
    db.commit()
    header = {
        "project_id": str(project.id),
        "version": version,
        "bundle_hash": H2,
        "refs_digest": None,
        "origin_url": "https://example.org/r.git",
        "pinned_ref": None,
        "base_version": version - 1,
        "run_id": None,
        "message_id": str(snap.message_id),
        "cause": "run",
        "created_at": created.isoformat(),
    }
    index.write_snapshot_index(
        bkt,
        header,
        [{"path": path, "hash": H, "size": 3, "mtime_ns": 5, "mode": 0o644}],
        [
            {
                "path": "empty",
                "kind": "dir",
                "target": None,
                "mtime_ns": None,
                "mode": 0o755,
            },
            {
                "path": "link",
                "kind": "link",
                "target": path,
                "mtime_ns": 7,
                "mode": None,
            },
        ],
    )


def _pointer(db: Session, bkt: Bucket, name: str, files: list[str]) -> None:
    created = utcnow() - timedelta(hours=1)
    db.add(StoreName(tier=StoreTier.PUBLIC, name=name))
    for path in files:
        db.add(
            StorePointer(
                tier=StoreTier.PUBLIC,
                key=f"{name}/{path}" if path else name,
                hash=H,
                size=3,
                created_at=created,
            )
        )
    db.commit()
    index.write_pointer_index(
        bkt,
        "public",
        name,
        [{"path": p, "hash": H, "size": 3} for p in files],
        None,
        created,
    )


def _state(db: Session):
    pointers = sorted(
        (
            p.namespace.value,
            p.key,
            p.hash,
            p.size,
            p.mtime_ns,
            p.mode,
            # Snapshot rows take their snapshot's time, the index has no per-file one.
            p.created_at if p.namespace == StoreNamespace.CACHE else None,
        )
        for p in db.scalars(select(StorePointer))
    )
    names = sorted(n.name for n in db.scalars(select(StoreName)))
    snaps = sorted(
        (
            str(s.project_id),
            s.version,
            s.bundle_hash,
            s.origin_url,
            s.base_version,
            s.cause.value,
            str(s.message_id),
            s.created_at,
        )
        for s in db.scalars(select(StoreSnapshot))
    )
    entries = sorted(
        (
            db.get(StoreSnapshot, e.snapshot_id).version,
            e.path,
            e.kind.value,
            e.target,
            e.mtime_ns,
            e.mode,
        )
        for e in db.scalars(select(StoreSnapshotEntry))
    )
    versions = sorted(
        (str(p.id), p.snapshot_version) for p in db.scalars(select(Project))
    )
    return pointers, names, snaps, entries, versions


def _wipe(db: Session) -> None:
    db.execute(delete(StorePointer))
    db.execute(delete(StoreName))
    db.execute(delete(StoreSnapshotEntry))
    db.execute(delete(StoreSnapshot))
    for p in db.scalars(select(Project)):
        p.snapshot_version = None
    db.commit()


@pytest.fixture
def world(engine_db: Session, bkt: Bucket):
    project = _project(engine_db)
    _snapshot(engine_db, bkt, project, 1, "a.txt")
    _snapshot(engine_db, bkt, project, 2, "b.txt")
    _pointer(engine_db, bkt, "tree", ["x.csv", "y/z.csv"])
    _pointer(engine_db, bkt, "single", [""])
    return engine_db, bkt, project


def test_a_wiped_database_comes_back_equal(world) -> None:
    db, bkt, _ = world
    before = _state(db)
    _wipe(db)

    report = reindex(db, bkt)

    assert _state(db) == before
    assert report.snapshots == 2
    assert report.pointers == 2
    assert report.orphans == []
    assert report.unparseable == []


def test_an_index_object_without_a_row_is_adopted(world) -> None:
    db, bkt, project = world
    header = {
        "project_id": str(project.id),
        "version": 3,
        "bundle_hash": H2,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "base_version": 2,
        "run_id": str(uuid.uuid4()),
        "message_id": None,
        "cause": "turn",
        "created_at": utcnow().isoformat(),
    }
    index.write_snapshot_index(
        bkt, header, [{"path": "c.txt", "hash": H, "size": 3}], []
    )

    report = reindex(db, bkt)

    assert report.snapshots == 1
    assert report.unparseable == []
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == 3
    snap = db.scalar(select(StoreSnapshot).where(StoreSnapshot.version == 3))
    assert snap.run_id is None  # the run row is gone from this database
    assert [
        p.key
        for p in db.scalars(
            select(StorePointer).where(StorePointer.snapshot_id == snap.id)
        )
    ] == ["c.txt"]


def test_a_second_run_changes_nothing(world) -> None:
    db, bkt, _ = world
    _wipe(db)
    reindex(db, bkt)
    after_first = _state(db)

    report = reindex(db, bkt)

    assert _state(db) == after_first
    assert report.snapshots == 0
    assert report.pointers == 0


def test_orphans_and_unparseable_objects_are_reported(world) -> None:
    db, bkt, _ = world
    ghost = uuid.uuid4()
    index.write_snapshot_index(
        bkt,
        {
            "project_id": str(ghost),
            "version": 1,
            "bundle_hash": None,
            "refs_digest": None,
            "origin_url": None,
            "pinned_ref": None,
            "base_version": 0,
            "run_id": None,
            "message_id": None,
            "cause": "run",
            "created_at": utcnow().isoformat(),
        },
        [],
        [],
    )
    bkt.put_bytes("index/pointers/public/broken.json", b"{not json")
    bkt.put_bytes("index/pointers/secret/other.json", b'{"tier":"secret"}')

    report = reindex(db, bkt)

    assert report.orphans == [index.snapshot_index_key(ghost, 1)]
    assert sorted(report.unparseable) == [
        "index/pointers/public/broken.json",
        "index/pointers/secret/other.json",
    ]


def test_the_command_prints_the_counts(world) -> None:
    db, _bkt, _ = world
    _wipe(db)

    result = CliRunner().invoke(main, ["manage", "reindex"])

    assert result.exit_code == 0, result.output
    assert "2 snapshots" in result.output
    assert "2 pointers" in result.output
