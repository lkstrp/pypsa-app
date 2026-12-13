"""`reindex` rebuilds pointers and snapshots from the bucket's index objects."""

from __future__ import annotations

import builtins
import json
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.bucket.client import ChunkList, Part
from pypsa_app.backend.errors import ConflictError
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
from pypsa_app.backend.services.store import reindex as reindex_mod
from pypsa_app.backend.services.store.reindex import reindex
from pypsa_app.cli import main
from tests.support import s3
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

H = "a" * 64
H2 = "b" * 64


@pytest.fixture
def bkt(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    settings_override(mode="server")
    with s3.store_bucket() as b:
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
    bkt.put_bytes(f"objects/{H}", b"abc")
    bkt.put_bytes(f"objects/{H2}", b"bundle")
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
    bkt.put_bytes(f"objects/{H}", b"abc")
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
    owners = {
        s.id: (str(s.project_id), s.version) for s in db.scalars(select(StoreSnapshot))
    }
    pointers = sorted(
        (
            p.namespace.value,
            p.key,
            p.hash,
            p.size,
            p.mtime_ns,
            p.mode,
            # A snapshot row belongs to one (project, version): swapped files differ.
            owners.get(p.snapshot_id, (None, None)),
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


def _write_snapshot(
    db: Session,
    bkt: Bucket,
    files: list[dict],
    entries: list[dict],
    *,
    version: object = 1,
) -> str:
    project = _project(db)
    header = {
        "project_id": str(project.id),
        "version": version,
        "bundle_hash": H2,
        "refs_digest": None,
        "origin_url": "https://example.org/r.git",
        "pinned_ref": None,
        "base_version": 0,
        "run_id": None,
        "message_id": str(uuid.uuid4()),
        "cause": "run",
        "created_at": utcnow().isoformat(),
    }
    index.write_snapshot_index(bkt, header, files, entries)
    return index.snapshot_index_key(project.id, 1)


def _file(path: str = "a", size: object = 3) -> dict:
    return {"path": path, "hash": H, "size": size, "mtime_ns": 5, "mode": 0o644}


def _dir(path: str) -> dict:
    return {
        "path": path,
        "kind": "dir",
        "target": None,
        "mtime_ns": None,
        "mode": 0o755,
    }


def test_a_snapshot_index_with_a_repeated_file_path_is_unparseable(db, bkt) -> None:
    key = _write_snapshot(db, bkt, [_file(), _file()], [])

    report = reindex(db, bkt)

    assert report.unparseable == [key]


def test_a_snapshot_index_with_a_repeated_entry_path_is_unparseable(db, bkt) -> None:
    key = _write_snapshot(db, bkt, [], [_dir("assets"), _dir("assets")])

    report = reindex(db, bkt)

    assert report.unparseable == [key]


def test_a_snapshot_index_with_a_path_in_files_and_entries_is_unparseable(
    db, bkt
) -> None:
    key = _write_snapshot(db, bkt, [_file("a")], [_dir("a")])

    report = reindex(db, bkt)

    assert report.unparseable == [key]


def test_a_pointer_index_with_a_repeated_path_is_unparseable(db, bkt) -> None:
    index.write_pointer_index(
        bkt,
        "public",
        "dup",
        [{"path": "a", "hash": H, "size": 3}] * 2,
        None,
        utcnow(),
    )

    report = reindex(db, bkt)

    assert report.unparseable == ["index/pointers/public/dup.json"]


def _pointer_bytes(files: list[dict]) -> bytes:
    return json.dumps(
        {
            "tier": "public",
            "key": "k",
            "run_id": None,
            "created_at": utcnow().isoformat(),
            "files": files,
        }
    ).encode()


def test_a_negative_size_is_unparseable_and_zero_is_valid(db, bkt) -> None:
    key = _write_snapshot(db, bkt, [_file(size=-1)], [])

    report = reindex(db, bkt)

    assert report.unparseable == [key]
    doc = index.parse_pointer_index(
        _pointer_bytes([{"path": "", "hash": H, "size": 0}])
    )
    assert doc.files[0].size == 0


@pytest.mark.parametrize(
    "entry",
    [
        {"path": "l", "kind": "link", "target": None},
        {"path": "d", "kind": "dir", "target": "x"},
        {"path": "o", "kind": "socket", "target": None},
    ],
)
def test_a_malformed_entry_is_unparseable(db, bkt, entry) -> None:
    key = _write_snapshot(db, bkt, [], [entry])

    report = reindex(db, bkt)

    assert report.unparseable == [key]


def test_an_infinite_size_or_version_is_unparseable(db, bkt) -> None:
    bkt.put_bytes(
        "index/pointers/public/inf.json",
        _pointer_bytes([{"path": "", "hash": H, "size": 1e999}]),
    )
    key = _write_snapshot(db, bkt, [], [])
    doc = json.loads(bkt.get_bytes(key))
    doc["version"] = 1e999
    bkt.put_bytes(key, json.dumps(doc).encode())

    report = reindex(db, bkt)

    assert sorted(report.unparseable) == sorted(["index/pointers/public/inf.json", key])


def test_reindex_skips_an_index_whose_blobs_are_gone(world) -> None:
    db, bkt, project = world
    _wipe(db)
    bkt.delete_keys([f"objects/{H}"])

    report = reindex(db, bkt)

    db.refresh(project)
    assert report.snapshots == 0
    assert sorted(k for k in report.incomplete if k.startswith("projects/")) == [
        index.snapshot_index_key(project.id, 1),
        index.snapshot_index_key(project.id, 2),
    ]
    assert project.snapshot_version is None


def test_reindex_skips_an_index_whose_bundle_is_gone(world) -> None:
    db, bkt, _project = world
    _wipe(db)
    bkt.delete_keys([f"objects/{H2}"])

    report = reindex(db, bkt)

    assert report.snapshots == 0
    assert len([k for k in report.incomplete if k.startswith("projects/")]) == 2


def test_reindex_does_not_roll_back_a_concurrent_publish(world, monkeypatch) -> None:
    db, bkt, project = world
    _wipe(db)
    pid = project.id

    def max_then_publish(it, default=None):
        newest = builtins.max(it, default=default)
        db.add(
            StoreSnapshot(
                project_id=pid,
                version=3,
                base_version=2,
                bundle_hash=H2,
                origin_url="https://example.org/r.git",
                cause=SnapshotCause.RUN,
            )
        )
        db.execute(update(Project).where(Project.id == pid).values(snapshot_version=3))
        db.flush()
        return newest

    monkeypatch.setattr(reindex_mod, "max", max_then_publish, raising=False)
    reindex(db, bkt)

    version = db.scalar(select(Project.snapshot_version).where(Project.id == pid))
    assert version == 3


def test_a_pointer_index_with_a_missing_blob_is_incomplete(db, bkt) -> None:
    bkt.put_bytes("index/pointers/public/k.json", _pointer_bytes([_file("", 3)]))

    report = reindex(db, bkt)

    assert report.pointers == 0
    assert report.incomplete == ["index/pointers/public/k.json"]
    assert db.scalar(select(StoreName).where(StoreName.name == "k")) is None


def test_a_pointer_blob_of_the_wrong_size_is_incomplete(db, bkt) -> None:
    bkt.put_bytes(f"objects/{H}", b"toolong")
    bkt.put_bytes("index/pointers/public/k.json", _pointer_bytes([_file("", 3)]))

    report = reindex(db, bkt)

    assert report.incomplete == ["index/pointers/public/k.json"]


P1, P2 = "c" * 64, "d" * 64


def test_a_pointer_whose_chunk_is_gone_is_incomplete(db, bkt) -> None:
    bkt.put_bytes(f"objects/{P1}", b"ab")
    bkt.write_chunk_list(H, ChunkList(3, 2, (Part(P1, 2), Part(P2, 1))))
    bkt.put_bytes("index/pointers/public/k.json", _pointer_bytes([_file("", 3)]))

    report = reindex(db, bkt)

    assert report.pointers == 0
    assert report.incomplete == ["index/pointers/public/k.json"]


def test_a_pointer_with_all_its_chunks_is_restored(db, bkt) -> None:
    bkt.put_bytes(f"objects/{P1}", b"ab")
    bkt.put_bytes(f"objects/{P2}", b"c")
    bkt.write_chunk_list(H, ChunkList(3, 2, (Part(P1, 2), Part(P2, 1))))
    bkt.put_bytes("index/pointers/public/k.json", _pointer_bytes([_file("", 3)]))

    report = reindex(db, bkt)

    assert (report.pointers, report.incomplete) == (1, [])


def test_a_snapshot_whose_chunk_is_gone_is_incomplete(db, bkt) -> None:
    bkt.put_bytes(f"objects/{H2}", b"bundle")
    bkt.put_bytes(f"objects/{P1}", b"ab")
    bkt.write_chunk_list(H, ChunkList(3, 2, (Part(P1, 2), Part(P2, 1))))
    key = _write_snapshot(db, bkt, [_file("a", 3)], [])

    report = reindex(db, bkt)

    assert report.snapshots == 0
    assert report.incomplete == [key]


def test_a_name_committed_during_recovery_does_not_stop_it(
    engine_db, bkt, monkeypatch
) -> None:
    db = engine_db
    project = _project(db)
    _snapshot(db, bkt, project, 1, "a.txt")
    _wipe(db)
    index.write_pointer_index(
        bkt, "public", "late", [{"path": "", "hash": H, "size": 3}], None, utcnow()
    )
    known = reindex_mod._known_runs

    def _publisher_commits(session, run_ids):
        if session.scalar(select(StoreName).where(StoreName.name == "late")):
            return known(session, run_ids)
        session.add(StoreName(tier=StoreTier.PUBLIC, name="late"))
        session.add(StorePointer(tier=StoreTier.PUBLIC, key="late", hash=H, size=3))
        session.commit()
        return known(session, run_ids)

    monkeypatch.setattr(reindex_mod, "_known_runs", _publisher_commits)

    report = reindex(db, bkt)

    assert report.snapshots == 1
    assert report.pointers == 0


def test_a_snapshot_committed_during_recovery_does_not_stop_it(
    engine_db, bkt, monkeypatch
) -> None:
    db = engine_db
    project = _project(db)
    _snapshot(db, bkt, project, 1, "a.txt")
    _snapshot(db, bkt, project, 2, "b.txt")
    _wipe(db)
    real = db.add_all
    calls = {"n": 0}

    def _clash(rows):
        rows = list(rows)
        if rows and isinstance(rows[0], StorePointer) and calls["n"] == 0:
            calls["n"] += 1
            raise IntegrityError("insert", {}, Exception("duplicate"))
        real(rows)

    monkeypatch.setattr(db, "add_all", _clash)

    report = reindex(db, bkt)

    assert report.snapshots == 1  # the clashing version is skipped, the next restored


def test_reindex_refuses_while_the_collector_lock_is_held(world, monkeypatch) -> None:
    db, bkt, _ = world
    _wipe(db)
    monkeypatch.setattr(reindex_mod, "try_advisory_xact_lock", lambda *_a: False)

    with pytest.raises(ConflictError):
        reindex(db, bkt)

    assert _state(db)[0] == []


def test_the_command_prints_incomplete_indexes(world) -> None:
    db, bkt, _ = world
    _wipe(db)
    bkt.delete_keys([f"objects/{H}"])

    result = CliRunner().invoke(main, ["manage", "reindex"])

    assert result.exit_code == 0, result.output
    assert "incomplete (blobs missing)" in result.output


def test_the_command_says_when_the_collector_is_running(world, monkeypatch) -> None:
    monkeypatch.setattr(reindex_mod, "try_advisory_xact_lock", lambda *_a: False)

    result = CliRunner().invoke(main, ["manage", "reindex"])

    assert result.exit_code != 0
    assert "garbage collector" in result.output
