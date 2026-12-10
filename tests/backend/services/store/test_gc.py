"""Retention, the cache cap and the collector over moto."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import boto3
import pytest
from moto import mock_aws
from sqlalchemy import select

from pypsa_app.backend.bucket.client import (
    Bucket,
    BucketUnavailableError,
    ChunkList,
    Part,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnapshotCause,
    StoreGcCandidate,
    StoreName,
    StoreNamespace,
    StorePendingUpload,
    StorePointer,
    StoreSnapshot,
    StoreTier,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.store import UploadParts, UploadRequest
from pypsa_app.backend.services.store import (
    access,
    apply_cache_cap,
    apply_retention,
    collect,
    index,
    lookup_pointer,
)
from pypsa_app.backend.services.store.uploads import (
    request_part_urls,
    request_upload,
)
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

GRACE = 3600
LATER = timedelta(seconds=2 * GRACE)


@pytest.fixture
def bkt(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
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


@pytest.fixture(autouse=True)
def _settings() -> None:
    settings_override(
        mode="server",
        store_gc_grace_seconds=GRACE,
        store_retention_runs=2,
        store_retention_days=10,
        store_cache_cap_bytes=None,
    )


def _blob(bkt: Bucket, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    bkt.put_bytes(f"objects/{digest}", data)
    return digest


def _exists(bkt: Bucket, digest: str) -> bool:
    return bkt.head(digest) is not None


def _project(db: Session, version: int | None = None) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:6]}", snapshot_version=version)
    db.add(project)
    db.commit()
    return project


def _snapshot(
    db: Session,
    project: Project,
    version: int,
    *,
    cause: SnapshotCause = SnapshotCause.RUN,
    age: timedelta = timedelta(0),
    pinned: bool = False,
    files: dict[str, str] | None = None,
    bundle: str | None = None,
) -> StoreSnapshot:
    snap = StoreSnapshot(
        project_id=project.id,
        version=version,
        base_version=0,
        cause=cause,
        pinned=pinned,
        bundle_hash=bundle,
        created_at=utcnow() - age,
    )
    db.add(snap)
    db.flush()
    for path, digest in (files or {}).items():
        db.add(
            StorePointer(
                tier=StoreTier.PUBLIC,
                namespace=StoreNamespace.SNAPSHOT,
                snapshot_id=snap.id,
                key=path,
                hash=digest,
                size=1,
            )
        )
    db.commit()
    return snap


def _cache(db: Session, name: str, digest: str, size: int, used_ago: timedelta) -> None:
    db.add(StoreName(tier=StoreTier.PUBLIC, name=name))
    db.add(
        StorePointer(
            tier=StoreTier.PUBLIC,
            key=name,
            hash=digest,
            size=size,
            last_used_at=utcnow() - used_ago,
        )
    )
    db.commit()


def _run(db: Session, project: Project, **kw: object) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=RunStatus.RUNNING,
        **kw,
    )
    db.add(run)
    db.commit()
    return run


def _two_passes(db: Session, bkt: Bucket) -> None:
    collect(db, bkt, utcnow())
    collect(db, bkt, utcnow() + LATER)


def test_snapshot_blob_and_bundle_survive(db: Session, bkt: Bucket) -> None:
    project = _project(db, 1)
    named = _blob(bkt, b"file")
    bundle = _blob(bkt, b"bundle")
    _snapshot(db, project, 1, files={"a": named}, bundle=bundle)

    _two_passes(db, bkt)

    assert _exists(bkt, named)
    assert _exists(bkt, bundle)
    assert db.scalars(select(StoreGcCandidate)).all() == []


def test_unreferenced_blob_survives_first_pass_and_goes_after_grace(
    db: Session, bkt: Bucket
) -> None:
    orphan = _blob(bkt, b"orphan")

    first = collect(db, bkt, utcnow())
    assert first.candidates == 1
    assert _exists(bkt, orphan)

    inside = collect(db, bkt, utcnow() + timedelta(seconds=GRACE // 2))
    assert inside.deleted == 0
    assert _exists(bkt, orphan)

    after = collect(db, bkt, utcnow() + LATER)
    assert after.deleted == 1
    assert not _exists(bkt, orphan)
    assert db.scalars(select(StoreGcCandidate)).all() == []


def test_grace_counts_from_the_candidate_not_from_the_upload(
    db: Session, bkt: Bucket
) -> None:
    """A long-uploaded blob found unreachable just now is not deleted that pass."""
    old = _blob(bkt, b"old")

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert _exists(bkt, old)


def test_young_bucket_object_survives_an_old_candidate(
    db: Session, bkt: Bucket
) -> None:
    fresh = _blob(bkt, b"fresh")
    db.add(StoreGcCandidate(digest=fresh, first_unreachable_at=utcnow() - LATER))
    db.commit()

    result = collect(db, bkt, utcnow())

    assert result.deleted == 0
    assert _exists(bkt, fresh)


def test_a_blob_named_again_loses_its_candidate_row(db: Session, bkt: Bucket) -> None:
    digest = _blob(bkt, b"late")
    collect(db, bkt, utcnow())
    project = _project(db, 1)
    _snapshot(db, project, 1, files={"a": digest})

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert result.revived == 1
    assert _exists(bkt, digest)
    assert db.scalars(select(StoreGcCandidate)).all() == []


def test_a_commit_between_the_passes_marks_saves_the_blob(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark is read again right before deleting."""
    digest = _blob(bkt, b"raced")
    collect(db, bkt, utcnow())
    project = _project(db, 1)
    real = bkt.list_objects
    calls: list[int] = []

    def _list_then_commit(prefix: str) -> list:
        calls.append(1)
        # The third listing is the delete loop's, after the mark was read.
        if len(calls) == 3:
            _snapshot(db, project, 1, files={"a": digest})
        return real(prefix)

    monkeypatch.setattr(bkt, "list_objects", _list_then_commit)

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert _exists(bkt, digest)


def test_a_commit_during_the_delete_loop_saves_its_blob(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reachability is read per digest, not once before the loop."""
    first, second = sorted([_blob(bkt, b"loop-a"), _blob(bkt, b"loop-b")])
    collect(db, bkt, utcnow())
    project = _project(db, 1)
    real = bkt.delete_keys
    calls: list[int] = []

    def _delete_then_commit(keys: list[str]) -> None:
        real(keys)
        calls.append(1)
        if len(calls) == 1:
            _snapshot(db, project, 1, files={"a": second})

    monkeypatch.setattr(bkt, "delete_keys", _delete_then_commit)

    collect(db, bkt, utcnow() + LATER)

    assert not _exists(bkt, first)
    assert _exists(bkt, second)


def test_a_part_named_by_another_chunk_list_in_the_bucket_survives(
    db: Session, bkt: Bucket
) -> None:
    shared, own = _blob(bkt, b"shared-part"), _blob(bkt, b"own-part")
    old = hashlib.sha256(b"old").hexdigest()
    bkt.write_chunk_list(old, ChunkList(16, 8, (Part(shared, 8), Part(own, 8))))
    collect(db, bkt, utcnow())
    new = hashlib.sha256(b"new").hexdigest()
    bkt.write_chunk_list(new, ChunkList(8, 8, (Part(shared, 8),)))

    collect(db, bkt, utcnow() + LATER)

    assert bkt.chunk_list(old) is None
    assert not _exists(bkt, own)
    assert _exists(bkt, shared)


def test_list_calls_do_not_grow_with_the_number_of_due_digests(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _list_calls(count: int) -> int:
        for i in range(count):
            _blob(bkt, f"due-{count}-{i}".encode())
        bkt.write_chunk_list(
            hashlib.sha256(b"keep-list").hexdigest(), ChunkList(8, 8, ())
        )
        collect(db, bkt, utcnow())
        real = bkt.list_objects
        calls: list[str] = []

        def _counting(prefix: str) -> object:
            calls.append(prefix)
            return real(prefix)

        monkeypatch.setattr(bkt, "list_objects", _counting)
        result = collect(db, bkt, utcnow() + LATER)
        monkeypatch.setattr(bkt, "list_objects", real)
        assert result.deleted >= count
        return len(calls)

    assert _list_calls(2) == _list_calls(8)


def test_a_chunk_list_gone_before_it_is_read_does_not_crash_the_pass(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    orphan = _blob(bkt, b"orphan")
    other = hashlib.sha256(b"other").hexdigest()
    bkt.write_chunk_list(other, ChunkList(8, 8, (Part(orphan, 8),)))
    collect(db, bkt, utcnow())
    real = bkt.chunk_list
    monkeypatch.setattr(bkt, "chunk_list", lambda d: None if d == other else real(d))

    collect(db, bkt, utcnow() + LATER)


def test_live_pending_upload_protects(db: Session, bkt: Bucket) -> None:
    project = _project(db)
    run = _run(db, project)
    digest = _blob(bkt, b"inflight")
    db.add(StorePendingUpload(digest=digest, run_id=run.id))
    db.commit()

    _two_passes(db, bkt)

    assert _exists(bkt, digest)


def test_a_blob_reported_present_to_a_run_is_kept_until_its_commit(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db)
    run = _run(db, project)
    digest = _blob(bkt, b"recomputed")
    collect(db, bkt, utcnow())

    result = request_upload(db, UploadRequest(hash=digest, size=10), run.id)
    collect(db, bkt, utcnow() + LATER)

    assert result.state == "present"
    assert _exists(bkt, digest)


def test_a_part_already_present_is_kept_until_completion(
    db: Session, bkt: Bucket
) -> None:
    settings_override(store_part_size=8)
    project = _project(db)
    run = _run(db, project)
    p1 = _blob(bkt, b"part-one")
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    p2 = hashlib.sha256(b"part-two").hexdigest()
    collect(db, bkt, utcnow())

    urls = request_part_urls(
        db, UploadParts(hash=whole, size=16, parts=[p1, p2]), run.id
    )
    collect(db, bkt, utcnow() + LATER)

    assert urls.urls[0] is None
    assert _exists(bkt, p1)


def test_expired_pending_upload_releases_the_blob(db: Session, bkt: Bucket) -> None:
    project = _project(db)
    run = _run(db, project)
    run.status = RunStatus.COMPLETED
    run.published = True
    run.completed_at = utcnow() - timedelta(days=30)
    digest = _blob(bkt, b"gone")
    db.add(StorePendingUpload(digest=digest, run_id=run.id))
    db.commit()

    _two_passes(db, bkt)

    assert not _exists(bkt, digest)


def test_run_log_is_kept(db: Session, bkt: Bucket) -> None:
    project = _project(db)
    log = _blob(bkt, b"console")
    _run(db, project, log_hash=log)

    _two_passes(db, bkt)

    assert _exists(bkt, log)


def test_chunked_blob_kept_while_named_and_removed_with_parts_when_not(
    db: Session, bkt: Bucket
) -> None:
    p1, p2 = _blob(bkt, b"part-one"), _blob(bkt, b"part-two")
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    bkt.write_chunk_list(whole, ChunkList(16, 8, (Part(p1, 8), Part(p2, 8))))
    project = _project(db, 1)
    snap = _snapshot(db, project, 1, files={"big": whole})

    _two_passes(db, bkt)
    assert _exists(bkt, p1)
    assert bkt.chunk_list(whole) is not None

    db.delete(snap)
    db.commit()
    _two_passes(db, bkt)

    assert not _exists(bkt, p1)
    assert not _exists(bkt, p2)
    assert bkt.chunk_list(whole) is None


def test_non_digest_keys_are_never_touched(db: Session, bkt: Bucket) -> None:
    bkt.put_bytes("objects/not-a-digest", b"x")
    bkt.put_bytes("index/pointers/public/x.json", b"{}")

    _two_passes(db, bkt)

    assert bkt.get_bytes("objects/not-a-digest") == b"x"
    assert bkt.get_bytes("index/pointers/public/x.json") == b"{}"


def _index_object(bkt: Bucket, project: Project, version: int) -> str:
    key = index.snapshot_index_key(project.id, version)
    bkt.put_bytes(key, json.dumps({"version": version}).encode())
    return key


def test_retention_keeps_current_k_runs_n_days_and_pinned(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db, 9)
    day = timedelta(days=1)
    for v in (1, 2, 3, 4):
        _snapshot(db, project, v, age=day * 30)  # runs, K=2 keeps 4 and 3
    _snapshot(db, project, 5, cause=SnapshotCause.TURN, age=day * 20)  # old
    _snapshot(db, project, 6, cause=SnapshotCause.UPLOAD, age=day * 2)  # young
    _snapshot(db, project, 7, cause=SnapshotCause.WRITE, age=day * 40)  # old
    _snapshot(db, project, 8, cause=SnapshotCause.BACKFILL, age=day * 3)  # young
    _snapshot(db, project, 10, cause=SnapshotCause.TURN, age=day * 40, pinned=True)
    _snapshot(db, project, 9, cause=SnapshotCause.TURN, age=day * 40)  # current
    keys = {v: _index_object(bkt, project, v) for v in range(1, 11)}

    result = apply_retention(db, utcnow())

    kept = set(
        db.scalars(
            select(StoreSnapshot.version).where(StoreSnapshot.project_id == project.id)
        )
    )
    assert kept == {3, 4, 6, 8, 9, 10}
    assert result.snapshots == 4
    for v, key in keys.items():
        assert (bkt.get_bytes(key) is not None) == (v in kept)


def _kept(db: Session, project: Project) -> set[int]:
    return set(
        db.scalars(
            select(StoreSnapshot.version).where(StoreSnapshot.project_id == project.id)
        )
    )


def test_retention_keeps_the_base_a_live_run_started_on(
    db: Session, bkt: Bucket
) -> None:
    """A turn commits v6 mid-run; v5, the run's base, is no longer current."""
    project = _project(db, 6)
    day = timedelta(days=1)
    _snapshot(db, project, 4, cause=SnapshotCause.TURN, age=day * 40)
    _snapshot(db, project, 5, cause=SnapshotCause.TURN, age=day * 40)  # the base
    _snapshot(db, project, 6, cause=SnapshotCause.TURN, age=day * 1)
    _run(db, project, created_at=utcnow() - day * 5)

    apply_retention(db, utcnow())

    assert _kept(db, project) == {5, 6}


def test_retention_anchors_on_creation_not_on_start(db: Session, bkt: Bucket) -> None:
    """The base is read while restoring, before ``started_at`` is set."""
    project = _project(db, 6)
    day = timedelta(days=1)
    _snapshot(db, project, 5, cause=SnapshotCause.TURN, age=day * 40)  # the base
    _snapshot(db, project, 6, cause=SnapshotCause.TURN, age=day * 1)
    _run(db, project, created_at=utcnow() - day * 5, started_at=utcnow() - day * 1)

    apply_retention(db, utcnow())

    assert _kept(db, project) == {5, 6}


def test_retention_keeps_the_base_of_an_unpublished_run_with_a_valid_token(
    db: Session, bkt: Bucket
) -> None:
    settings_override(run_token_grace=3600)
    project = _project(db, 6)
    day = timedelta(days=1)
    _snapshot(db, project, 5, cause=SnapshotCause.TURN, age=day * 40)
    _snapshot(db, project, 6, cause=SnapshotCause.TURN, age=day * 1)
    run = _run(db, project, created_at=utcnow() - day * 5, published=False)
    run.status = RunStatus.COMPLETED
    run.completed_at = utcnow() - timedelta(minutes=1)
    db.commit()

    apply_retention(db, utcnow())

    assert _kept(db, project) == {5, 6}


def test_retention_ignores_a_settled_published_run(db: Session, bkt: Bucket) -> None:
    project = _project(db, 6)
    day = timedelta(days=1)
    _snapshot(db, project, 5, cause=SnapshotCause.TURN, age=day * 40)
    _snapshot(db, project, 6, cause=SnapshotCause.TURN, age=day * 1)
    run = _run(db, project, created_at=utcnow() - day * 5, published=True)
    run.status = RunStatus.COMPLETED
    run.completed_at = utcnow() - day * 4
    db.commit()

    apply_retention(db, utcnow())

    assert _kept(db, project) == {6}


def test_retention_drops_pointer_rows_with_the_version(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db, 2)
    digest = _blob(bkt, b"old-file")
    _snapshot(
        db,
        project,
        1,
        cause=SnapshotCause.TURN,
        age=timedelta(days=99),
        files={"f": digest},
    )
    _snapshot(db, project, 2, cause=SnapshotCause.TURN)

    apply_retention(db, utcnow())

    assert db.scalars(select(StorePointer)).all() == []
    _two_passes(db, bkt)
    assert not _exists(bkt, digest)


def test_cache_cap_evicts_lru_and_the_collector_removes_the_blob(
    db: Session, bkt: Bucket
) -> None:
    old, mid, new = _blob(bkt, b"a" * 10), _blob(bkt, b"b" * 10), _blob(bkt, b"c" * 10)
    _cache(db, "old", old, 10, timedelta(days=3))
    _cache(db, "mid", mid, 10, timedelta(days=2))
    _cache(db, "new", new, 10, timedelta(days=1))
    for name in ("old", "mid", "new"):
        index.write_pointer_index(bkt, "public", name, [], None, utcnow())
    settings_override(mode="server", store_cache_cap_bytes=20)

    result = apply_cache_cap(db)

    assert result.pointers == 1
    assert set(db.scalars(select(StoreName.name))) == {"mid", "new"}
    assert set(db.scalars(select(StorePointer.key))) == {"mid", "new"}
    assert bkt.get_bytes(index.pointer_index_key("public", "old")) is None
    assert bkt.get_bytes(index.pointer_index_key("public", "mid")) is not None
    _two_passes(db, bkt)
    assert not _exists(bkt, old)
    assert _exists(bkt, mid)
    assert _exists(bkt, new)


def _refuse_deletes(bkt: Bucket, monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(keys: list[str]) -> None:
        raise BucketUnavailableError("down")

    monkeypatch.setattr(bkt, "delete_keys", _refuse)


def test_retention_keeps_a_version_whose_index_delete_failed_and_retries(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db, 2)
    _snapshot(db, project, 1, cause=SnapshotCause.TURN, age=timedelta(days=99))
    _snapshot(db, project, 2, cause=SnapshotCause.TURN)
    key = _index_object(bkt, project, 1)
    real = bkt.delete_keys
    _refuse_deletes(bkt, monkeypatch)

    result = apply_retention(db, utcnow())

    assert (result.snapshots, result.index_failures) == (0, 1)
    assert _kept(db, project) == {1, 2}
    monkeypatch.setattr(bkt, "delete_keys", real)
    assert apply_retention(db, utcnow()).snapshots == 1
    assert _kept(db, project) == {2}
    assert bkt.get_bytes(key) is None


def test_cache_cap_keeps_a_name_whose_index_delete_failed_and_retries(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache(db, "old", _blob(bkt, b"a" * 10), 10, timedelta(days=3))
    _cache(db, "new", _blob(bkt, b"b" * 10), 10, timedelta(days=1))
    index.write_pointer_index(bkt, "public", "old", [], None, utcnow())
    settings_override(mode="server", store_cache_cap_bytes=10)
    real = bkt.delete_keys
    _refuse_deletes(bkt, monkeypatch)

    assert apply_cache_cap(db).pointers == 0
    assert set(db.scalars(select(StoreName.name))) == {"old", "new"}
    monkeypatch.setattr(bkt, "delete_keys", real)
    assert apply_cache_cap(db).pointers == 1
    assert set(db.scalars(select(StoreName.name))) == {"new"}
    assert bkt.get_bytes(index.pointer_index_key("public", "old")) is None


def test_cache_cap_unset_evicts_nothing(db: Session, bkt: Bucket) -> None:
    _cache(db, "x", _blob(bkt, b"x"), 10**9, timedelta(days=9))

    assert apply_cache_cap(db).pointers == 0


def test_lookup_touches_last_used_at_at_most_hourly(db: Session, bkt: Bucket) -> None:
    digest = _blob(bkt, b"t")
    _cache(db, "t", digest, 1, timedelta(days=2))

    lookup_pointer(db, "t")
    row = db.scalars(select(StorePointer)).one()
    db.refresh(row)
    first = row.last_used_at
    assert first is not None
    assert first > utcnow() - timedelta(minutes=5)

    row.last_used_at = first - timedelta(minutes=10)
    db.commit()
    lookup_pointer(db, "t")
    db.refresh(row)
    assert row.last_used_at == first - timedelta(minutes=10)
