"""`reindex` rebuilds pointers and snapshots from the bucket's index objects."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.bucket.client import ChunkList, Part
from pypsa_app.backend.database import SweepLock, new_session, try_advisory_xact_lock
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
from pypsa_app.backend.schemas.store import StoreFile
from pypsa_app.backend.services.store import index
from pypsa_app.backend.services.store.pointers import files_digest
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


def _file(path: str = "a", size: object = 3, *, tracked: bool = False) -> dict:
    return {
        "path": path,
        "hash": H,
        "size": size,
        "mtime_ns": 5,
        "mode": 0o644,
        "tracked": tracked,
    }


def _dir(path: str) -> dict:
    return {
        "path": path,
        "kind": "dir",
        "target": None,
        "mtime_ns": None,
        "mode": 0o755,
    }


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


@pytest.fixture
def bkt() -> Iterator[Bucket]:
    settings_override(mode="server")
    with s3.store_bucket() as b:
        bucket_client.install(b)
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
        git_sha="1" * 40,
        tracked_links={"l": path},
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
            tracked=True,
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
        "git_sha": "1" * 40,
        "tracked_links": {"l": path},
        "base_version": version - 1,
        "run_id": None,
        "cause": "run",
        "created_at": created.isoformat(),
    }
    index.write_snapshot_index(
        bkt,
        header,
        [_file(path, tracked=True)],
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
    digest = files_digest([StoreFile(path=p, hash=H, size=3) for p in files])
    db.add(StoreName(tier=StoreTier.PUBLIC, name=name, files_digest=digest))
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
            p.tracked,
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
            s.git_sha,
            s.tracked_links,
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


def test_a_wiped_database_comes_back_equal_and_a_second_run_changes_nothing(
    world,
) -> None:
    db, bkt, _ = world
    before = _state(db)
    _wipe(db)

    report = reindex(db, bkt)

    assert _state(db) == before
    assert report.snapshots == 2
    assert report.pointers == 2
    assert report.orphans == []
    assert report.unparseable == []

    again = reindex(db, bkt)

    assert _state(db) == before
    assert (again.snapshots, again.pointers) == (0, 0)


def test_an_evicted_name_is_restored_from_an_index_of_the_same_files(world) -> None:
    db, bkt, _ = world
    before = _state(db)
    db.execute(
        delete(StorePointer).where(StorePointer.namespace == StoreNamespace.CACHE)
    )
    db.commit()

    report = reindex(db, bkt)

    assert (report.pointers, report.incomplete) == (2, [])
    assert _state(db) == before


def test_an_index_with_other_files_than_the_name_kept_is_incomplete(world) -> None:
    db, bkt, _ = world
    db.execute(delete(StorePointer).where(StorePointer.key == "single"))
    db.commit()
    index.write_pointer_index(
        bkt, "public", "single", [{"path": "x", "hash": H, "size": 3}], None, utcnow()
    )

    report = reindex(db, bkt)

    assert report.incomplete == [index.pointer_index_key("public", "single")]
    assert report.pointers == 0
    assert db.scalar(select(StorePointer).where(StorePointer.key == "single/x")) is None


def test_an_index_object_without_a_row_is_adopted(world) -> None:
    db, bkt, project = world
    header = {
        "project_id": str(project.id),
        "version": 3,
        "bundle_hash": H2,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "git_sha": None,
        "tracked_links": {},
        "base_version": 2,
        "run_id": str(uuid.uuid4()),
        "cause": "turn",
        "created_at": utcnow().isoformat(),
    }
    index.write_snapshot_index(
        bkt, header, [{"path": "c.txt", "hash": H, "size": 3, "tracked": False}], []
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


def test_an_index_object_that_still_names_its_chat_message_is_adopted(world) -> None:
    db, bkt, project = world
    header = {
        "project_id": str(project.id),
        "version": 3,
        "bundle_hash": H2,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "git_sha": None,
        "tracked_links": {},
        "base_version": 2,
        "run_id": None,
        "message_id": str(uuid.uuid4()),
        "cause": "turn",
        "created_at": utcnow().isoformat(),
    }
    index.write_snapshot_index(bkt, header, [_file("c.txt", 3)], [])

    report = reindex(db, bkt)

    assert (report.snapshots, report.unparseable) == (1, [])
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == 3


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
            "git_sha": None,
            "tracked_links": {},
            "base_version": 0,
            "run_id": None,
            "cause": "run",
            "created_at": utcnow().isoformat(),
        },
        [],
        [],
    )
    bkt.put_bytes("index/pointers/public/broken.json", b"{not json")
    bkt.put_bytes("index/pointers/secret/other.json", b'{"tier":"secret"}')
    malformed = _write_snapshot(db, bkt, [_file(size=-1)], [])

    report = reindex(db, bkt)

    assert report.orphans == [index.snapshot_index_key(ghost, 1)]
    assert sorted(report.unparseable) == [
        "index/pointers/public/broken.json",
        "index/pointers/secret/other.json",
        malformed,
    ]


def test_the_command_prints_the_counts_and_the_incomplete_indexes(world) -> None:
    db, bkt, _ = world
    _wipe(db)
    lost = _file("") | {"hash": "e" * 64}
    index.write_pointer_index(bkt, "public", "lost", [lost], None, utcnow())

    result = CliRunner().invoke(main, ["manage", "reindex"])

    assert result.exit_code == 0, result.output
    assert "2 snapshots" in result.output
    assert "2 pointers" in result.output
    assert "incomplete (blobs missing)" in result.output
    assert "index/pointers/public/lost.json" in result.output


def _parse(files: list[dict], entries: list[dict] = (), **header: object) -> None:
    doc = {
        "project_id": str(uuid.uuid4()),
        "version": 1,
        "git_sha": None,
        "tracked_links": {},
        "base_version": 0,
        "cause": "run",
        "created_at": utcnow().isoformat(),
        "files": files,
        "entries": list(entries),
    }
    index.parse_snapshot_index(json.dumps(doc | header).encode())


@pytest.mark.parametrize(
    ("files", "entries", "header"),
    [
        pytest.param([_file(), _file()], [], {}, id="a-repeated-file-path"),
        pytest.param([], [_dir("d"), _dir("d")], {}, id="a-repeated-entry-path"),
        pytest.param([_file("a")], [_dir("a")], {}, id="a-path-in-files-and-entries"),
        pytest.param(
            [], [_dir("l") | {"kind": "link"}], {}, id="a-link-without-target"
        ),
        pytest.param([], [_dir("d") | {"target": "x"}], {}, id="a-dir-with-a-target"),
        pytest.param([], [_dir("o") | {"kind": "socket"}], {}, id="an-unknown-kind"),
        pytest.param([_file(size=-1)], [], {}, id="a-negative-size"),
        pytest.param([], [], {"version": 1e999}, id="an-infinite-version"),
    ],
)
def test_a_malformed_snapshot_index_does_not_parse(
    files: list[dict], entries: list[dict], header: dict[str, object]
) -> None:
    _parse([_file(size=0)], [_dir("d")])

    with pytest.raises(ValueError):  # noqa: PT011 what reindex reports as unparseable
        _parse(files, entries, **header)


@pytest.mark.parametrize(
    "files",
    [[_file(), _file()], [_file(size=-1)], [_file(size=1e999)]],
    ids=["a-repeated-path", "a-negative-size", "an-infinite-size"],
)
def test_a_malformed_pointer_index_does_not_parse(files: list[dict]) -> None:
    assert index.parse_pointer_index(_pointer_bytes([_file(size=0)])).files[0].size == 0

    with pytest.raises(ValueError):  # noqa: PT011 what reindex reports as unparseable
        index.parse_pointer_index(_pointer_bytes(files))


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
        "git_sha": None,
        "tracked_links": {},
        "base_version": 0,
        "run_id": None,
        "cause": "run",
        "created_at": utcnow().isoformat(),
    }
    index.write_snapshot_index(bkt, header, files, entries)
    return index.snapshot_index_key(project.id, 1)


@pytest.mark.parametrize("gone", [H, H2], ids=["a-file-blob", "the-bundle"])
def test_reindex_skips_an_index_whose_blob_or_bundle_is_gone(world, gone) -> None:
    db, bkt, project = world
    _wipe(db)
    bkt.delete_keys([f"objects/{gone}"])

    report = reindex(db, bkt)

    db.refresh(project)
    assert report.snapshots == 0
    assert sorted(k for k in report.incomplete if k.startswith("projects/")) == [
        index.snapshot_index_key(project.id, 1),
        index.snapshot_index_key(project.id, 2),
    ]
    assert project.snapshot_version is None


def test_reindex_does_not_roll_back_a_concurrent_publish(world, at_checkpoint) -> None:
    db, bkt, project = world
    _wipe(db)
    pid = project.id

    def publish() -> None:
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

    at_checkpoint("store.reindex.newest_read", publish)
    reindex(db, bkt)

    version = db.scalar(select(Project.snapshot_version).where(Project.id == pid))
    assert version == 3


@pytest.mark.parametrize(
    "stored",
    [{}, {f"objects/{H}": b"toolong"}],
    ids=["a-missing-blob", "a-blob-of-the-wrong-size"],
)
def test_a_pointer_index_with_an_unusable_blob_is_incomplete(
    db, bkt, stored: dict[str, bytes]
) -> None:
    for key, data in stored.items():
        bkt.put_bytes(key, data)
    bkt.put_bytes("index/pointers/public/k.json", _pointer_bytes([_file("", 3)]))

    report = reindex(db, bkt)

    assert report.pointers == 0
    assert report.incomplete == ["index/pointers/public/k.json"]
    assert db.scalar(select(StoreName).where(StoreName.name == "k")) is None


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
    engine_db, bkt, at_checkpoint
) -> None:
    db = engine_db
    project = _project(db)
    _snapshot(db, bkt, project, 1, "a.txt")
    _wipe(db)
    index.write_pointer_index(
        bkt, "public", "late", [{"path": "", "hash": H, "size": 3}], None, utcnow()
    )

    def publisher_commits() -> None:
        digest = files_digest([StoreFile(path="", hash=H, size=3)])
        db.add(StoreName(tier=StoreTier.PUBLIC, name="late", files_digest=digest))
        db.add(StorePointer(tier=StoreTier.PUBLIC, key="late", hash=H, size=3))
        db.commit()

    at_checkpoint("store.reindex.pointer_checked", publisher_commits)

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


def test_reindex_refuses_while_the_collector_lock_is_held(world) -> None:
    db, bkt, _ = world
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")
    _wipe(db)

    with new_session() as holder:
        assert try_advisory_xact_lock(holder, SweepLock.STORE_GC)
        with pytest.raises(ConflictError):
            reindex(db, bkt)

    assert _state(db)[0] == []


def test_the_command_says_when_the_collector_is_running(world) -> None:
    db, _, _ = world
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")

    with new_session() as holder:
        assert try_advisory_xact_lock(holder, SweepLock.STORE_GC)
        result = CliRunner().invoke(main, ["manage", "reindex"])

    assert result.exit_code != 0
    assert "garbage collector" in result.output


def test_reindex_restores_the_git_fields(db, bkt) -> None:
    project = _project(db)
    bkt.put_bytes(f"objects/{H}", b"abc")
    links = {"data/latest": "../a"}
    header = {
        "project_id": str(project.id),
        "version": 1,
        "bundle_hash": None,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "git_sha": "1" * 40,
        "tracked_links": links,
        "base_version": 0,
        "run_id": None,
        "cause": "upload",
        "created_at": utcnow().isoformat(),
    }
    index.write_snapshot_index(
        bkt, header, [_file("a", 3, tracked=True), _file("b", 3)], []
    )

    reindex(db, bkt)

    snap = db.scalar(select(StoreSnapshot))
    assert (snap.git_sha, snap.tracked_links) == ("1" * 40, links)
    rows = db.scalars(select(StorePointer).order_by(StorePointer.key))
    assert [(r.key, r.tracked) for r in rows] == [("a", True), ("b", False)]


@pytest.mark.parametrize("tracked", [None, "yes"])
def test_a_snapshot_row_without_a_tracked_flag_is_unparseable(db, bkt, tracked) -> None:
    row = _file("a", 3)
    if tracked is None:
        del row["tracked"]
    else:
        row["tracked"] = tracked
    key = _write_snapshot(db, bkt, [row], [])

    report = reindex(db, bkt)

    assert report.unparseable == [key]
