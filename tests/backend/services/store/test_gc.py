"""Retention, the cache cap and the collector over moto."""

from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import nullcontext
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete, event, select

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.bucket.client import (
    Bucket,
    BucketUnavailableError,
    ChunkList,
    Part,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunDelivery,
    RunInput,
    RunStatus,
    SnapshotCause,
    StoreGcCandidate,
    StoreName,
    StoreNamespace,
    StorePendingUpload,
    StorePointer,
    StoreSnapshot,
    StoreTier,
    Study,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.store import (
    StoreFile,
    UploadComplete,
    UploadParts,
    UploadRequest,
)
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.queries import run_inputs_page
from pypsa_app.backend.services.store import (
    apply_cache_cap,
    apply_retention,
    collect,
    index,
    lookup_pointer,
)
from pypsa_app.backend.services.store.gc import CapResult
from pypsa_app.backend.services.store.pending import claim_digests
from pypsa_app.backend.services.store.pointers import files_digest, write_pointer
from pypsa_app.backend.services.store.uploads import (
    complete_upload,
    request_part_urls,
    request_upload,
)
from tests.support import s3
from tests.support.log_segments import add_segment
from tests.support.settings import settings_override
from tests.support.statements import captured_statements
from tests.support.study import study_of, study_run

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any

    from sqlalchemy.orm import Session

GRACE = 3600
LATER = timedelta(seconds=2 * GRACE)


@pytest.fixture
def bkt() -> Iterator[Bucket]:
    with s3.store_bucket() as b:
        bucket_client.install(b)
        yield b


@pytest.fixture(autouse=True)
def _settings() -> None:
    settings_override(
        mode="server",
        store={
            "gc_grace_seconds": GRACE,
            "retention_runs": 2,
            "retention_days": 10,
            "cache_cap_bytes": None,
        },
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
    files = [StoreFile(path="", hash=digest, size=size)]
    db.add(
        StoreName(tier=StoreTier.PUBLIC, name=name, files_digest=files_digest(files))
    )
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
        **{"status": RunStatus.RUNNING, **kw},
    )
    db.add(run)
    db.commit()
    return run


def _inputs(db: Session, run: Run, **files: str | None) -> None:
    for name, digest in files.items():
        db.add(RunInput(run_id=run.id, path=f"data/{name}", size=1, hash=digest))
    db.commit()


def _cited_run(db: Session, project: Project, **files: str | None) -> Run:
    run = study_run(db, study=study_of(db, project))
    _inputs(db, run, **files)
    return run


def _two_passes(db: Session, bkt: Bucket) -> None:
    collect(db, bkt, utcnow())
    collect(db, bkt, utcnow() + LATER)


def test_every_blob_a_retained_row_names_survives_and_goes_once_unnamed(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db, 1)
    names = ("file", "bundle", "log", "segment")
    blobs = {name: _blob(bkt, name.encode()) for name in names}
    snap = _snapshot(db, project, 1, files={"a": blobs["file"]}, bundle=blobs["bundle"])
    run = _run(db, project, log_hash=blobs["log"])
    segment = add_segment(db, run.id, blobs["segment"])

    _two_passes(db, bkt)

    assert {n for n, d in blobs.items() if _exists(bkt, d)} == set(names)
    assert db.scalars(select(StoreGcCandidate)).all() == []

    db.delete(snap)
    db.delete(segment)
    run.log_hash = None
    db.commit()
    _two_passes(db, bkt)

    assert {n for n, d in blobs.items() if _exists(bkt, d)} == set()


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
    """A long-uploaded blob found unreachable just now keeps a whole grace."""
    old = _blob(bkt, b"old")
    found = utcnow() + LATER

    assert collect(db, bkt, found).deleted == 0
    assert collect(db, bkt, found + timedelta(seconds=GRACE // 2)).deleted == 0
    assert _exists(bkt, old)
    assert collect(db, bkt, found + LATER).deleted == 1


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


def test_a_row_committed_after_the_mark_saves_the_blob_it_names(
    db: Session, bkt: Bucket, at_checkpoint: Any
) -> None:
    """Whatever names a blob is read again under the lock, right before deleting."""
    names = ("file", "bundle", "log", "segment", "pending")
    blobs = {name: _blob(bkt, name.encode()) for name in names}
    collect(db, bkt, utcnow())
    project = _project(db, 1)

    def _commit() -> None:
        with new_session() as other:
            _snapshot(
                other, project, 1, files={"a": blobs["file"]}, bundle=blobs["bundle"]
            )
            run = _run(other, project, log_hash=blobs["log"])
            add_segment(other, run.id, blobs["segment"])
            other.add(StorePendingUpload(digest=blobs["pending"], run_id=run.id))
            other.commit()

    at_checkpoint("store.gc.digest_before_lock", _commit)

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert {n for n, d in blobs.items() if _exists(bkt, d)} == set(names)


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
    settings_override(store={"part_size": 8})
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


def test_a_part_stored_only_as_chunks_gets_a_put_url(db: Session, bkt: Bucket) -> None:
    # Chunked at part size 2, then the setting grows to 4 and the blob is a part.
    settings_override(store={"part_size": 4})
    run = _run(db, _project(db))
    a = _blob(bkt, b"ab")
    b = _blob(bkt, b"c")
    tail = hashlib.sha256(b"abc").hexdigest()
    bkt.write_chunk_list(tail, ChunkList(3, 2, (Part(a, 2), Part(b, 1))))
    head = _blob(bkt, b"WXYZ")
    whole = hashlib.sha256(b"WXYZabc").hexdigest()

    urls = request_part_urls(
        db, UploadParts(hash=whole, size=7, parts=[head, tail]), run.id
    )

    assert urls.urls[0] is None
    assert urls.urls[1] is not None


def _count_heads(bkt: Bucket, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    headed: list[str] = []
    real = bkt.head

    def _head(d: str) -> int | None:
        headed.append(d)
        return real(d)

    monkeypatch.setattr(bkt, "head", _head)
    return headed


def test_presigning_a_new_blob_heads_it_once(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, _project(db))
    digest = hashlib.sha256(b"new blob").hexdigest()
    headed = _count_heads(bkt, monkeypatch)

    result = request_upload(db, UploadRequest(hash=digest, size=8), run.id)

    assert result.state == "single"
    assert headed == [digest]


def test_part_urls_do_not_head_the_parent_blob(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(store={"part_size": 8})
    run = _run(db, _project(db))
    p1 = _blob(bkt, b"part-one")
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    p2 = hashlib.sha256(b"part-two").hexdigest()
    headed = _count_heads(bkt, monkeypatch)

    urls = request_part_urls(
        db, UploadParts(hash=whole, size=16, parts=[p1, p2]), run.id
    )

    assert urls.urls[0] is None
    assert urls.urls[1] is not None
    assert sorted(headed) == sorted([p1, p2])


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


def _listed(db: Session, run: Run) -> list[str]:
    page = run_inputs_page(db, run, limit=10, offset=0)
    return [item.path for item in page.items]


def test_a_cited_runs_input_outlives_its_snapshot_until_the_study_goes(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db, 9)
    cited, uncited = _blob(bkt, b"cited"), _blob(bkt, b"uncited")
    _snapshot(
        db,
        project,
        1,
        cause=SnapshotCause.TURN,
        age=timedelta(days=30),
        files={"data/a": cited, "data/b": uncited},
    )
    study_run_row = _cited_run(db, project, a=cited, unhashed=None)
    plain = _run(db, project)
    # Settled, so neither run holds its base snapshot any more.
    for run in (study_run_row, plain):
        run.status, run.delivery = RunStatus.COMPLETED, RunDelivery.DONE
        run.completed_at = utcnow() - timedelta(days=4)
    db.commit()
    _inputs(db, plain, b=uncited)

    apply_retention(db, utcnow())
    _two_passes(db, bkt)

    assert _kept(db, project) == set()
    assert _exists(bkt, cited)
    assert not _exists(bkt, uncited)
    assert _listed(db, study_run_row) == ["data/a", "data/unhashed"]
    assert _listed(db, plain) == ["data/b"]

    db.execute(delete(Study).where(Study.id == study_run_row.study_id))
    db.commit()
    _two_passes(db, bkt)

    assert not _exists(bkt, cited)
    assert _listed(db, study_run_row) == ["data/a", "data/unhashed"]


def test_deleting_a_cited_run_releases_its_input_blob(db: Session, bkt: Bucket) -> None:
    digest = _blob(bkt, b"input")
    run = _cited_run(db, _project(db), a=digest)
    _two_passes(db, bkt)
    assert _exists(bkt, digest)

    db.execute(delete(Run).where(Run.id == run.id))
    db.commit()
    _two_passes(db, bkt)

    assert not _exists(bkt, digest)
    assert db.scalars(select(RunInput)).all() == []


def test_a_cited_runs_chunked_input_keeps_its_parts(db: Session, bkt: Bucket) -> None:
    p1, p2 = _blob(bkt, b"input-one"), _blob(bkt, b"input-two")
    whole = hashlib.sha256(b"input-oneinput-two").hexdigest()
    bkt.write_chunk_list(whole, ChunkList(18, 9, (Part(p1, 9), Part(p2, 9))))
    _cited_run(db, _project(db), big=whole)

    _two_passes(db, bkt)

    assert _exists(bkt, p1)
    assert _exists(bkt, p2)
    assert bkt.chunk_list(whole) is not None


def test_a_study_run_committed_after_the_mark_saves_its_input(
    db: Session, bkt: Bucket, at_checkpoint: Any
) -> None:
    digest = _blob(bkt, b"late-input")
    collect(db, bkt, utcnow())
    project = _project(db)

    def _commit() -> None:
        with new_session() as other:
            _cited_run(other, other.get_one(Project, project.id), a=digest)

    at_checkpoint("store.gc.digest_before_lock", _commit)

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert _exists(bkt, digest)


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
    for v in (1, 2, 3, 4):  # runs, K=2 keeps 4 and 3
        _snapshot(db, project, v, age=day * 30, files={f"v{v}": "a" * 64})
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
    assert set(db.scalars(select(StorePointer.key))) == {"v3", "v4"}


def _kept(db: Session, project: Project) -> set[int]:
    return set(
        db.scalars(
            select(StoreSnapshot.version).where(StoreSnapshot.project_id == project.id)
        )
    )


@pytest.mark.parametrize(
    ("run_fields", "kept"),
    [
        pytest.param({}, {5, 6}, id="a-live-run-keeps-its-base"),
        # The base is read while restoring, before started_at is set.
        pytest.param(
            {"started_at": utcnow() - timedelta(days=1)},
            {5, 6},
            id="anchors-on-creation-not-on-start",
        ),
        pytest.param(
            {
                "delivery": RunDelivery.PENDING,
                "status": RunStatus.COMPLETED,
                "completed_at": utcnow() - timedelta(minutes=1),
            },
            {5, 6},
            id="an-unpublished-run-with-a-valid-token-keeps-its-base",
        ),
        pytest.param(
            {
                "delivery": RunDelivery.DONE,
                "status": RunStatus.COMPLETED,
                "completed_at": utcnow() - timedelta(days=4),
            },
            {6},
            id="a-settled-delivered-run-keeps-nothing",
        ),
    ],
)
def test_retention_keeps_the_base_of_a_run_that_can_still_commit(
    db: Session, bkt: Bucket, run_fields: dict[str, object], kept: set[int]
) -> None:
    """A turn commits v6 mid-run; v5, the run's base, is no longer current."""
    settings_override(runs={"token_grace": 3600})
    project = _project(db, 6)
    day = timedelta(days=1)
    _snapshot(db, project, 4, cause=SnapshotCause.TURN, age=day * 40)
    _snapshot(db, project, 5, cause=SnapshotCause.TURN, age=day * 40)  # the base
    _snapshot(db, project, 6, cause=SnapshotCause.TURN, age=day * 1)
    _run(db, project, created_at=utcnow() - day * 5, **run_fields)

    apply_retention(db, utcnow())

    assert _kept(db, project) == kept


def test_cache_cap_evicts_lru_and_the_collector_removes_the_blob(
    db: Session, bkt: Bucket
) -> None:
    old, mid, new = _blob(bkt, b"a" * 10), _blob(bkt, b"b" * 10), _blob(bkt, b"c" * 10)
    _cache(db, "old", old, 10, timedelta(days=3))
    _cache(db, "mid", mid, 10, timedelta(days=2))
    _cache(db, "new", new, 10, timedelta(days=1))
    for name in ("old", "mid", "new"):
        index.write_pointer_index(bkt, "public", name, [], None, utcnow())
    assert apply_cache_cap(db).pointers == 0  # no cap is set
    settings_override(mode="server", store={"cache_cap_bytes": 20})

    result = apply_cache_cap(db)

    assert result.pointers == 1
    assert set(db.scalars(select(StoreName.name))) == {"old", "mid", "new"}
    assert set(db.scalars(select(StorePointer.key))) == {"mid", "new"}
    assert bkt.get_bytes(index.pointer_index_key("public", "old")) is None
    assert bkt.get_bytes(index.pointer_index_key("public", "mid")) is not None
    _two_passes(db, bkt)
    assert not _exists(bkt, old)
    assert _exists(bkt, mid)
    assert _exists(bkt, new)


def test_cache_cap_counts_a_blob_once(db: Session, bkt: Bucket) -> None:
    digest = _blob(bkt, b"a" * 10)
    for key in ("one", "two", "tree/x", "tree/y/z"):
        _cache(db, key, digest, 10, timedelta(days=1))
    settings_override(mode="server", store={"cache_cap_bytes": 10})

    assert apply_cache_cap(db) == CapResult()
    assert len(db.scalars(select(StorePointer)).all()) == 4


def test_cache_cap_frees_a_shared_blob_only_with_its_last_name(
    db: Session, bkt: Bucket
) -> None:
    shared, own = _blob(bkt, b"a" * 10), _blob(bkt, b"b" * 10)
    _cache(db, "old", shared, 10, timedelta(days=3))
    _cache(db, "mid", shared, 10, timedelta(days=2))
    _cache(db, "new", own, 10, timedelta(days=1))
    settings_override(mode="server", store={"cache_cap_bytes": 10})

    assert apply_cache_cap(db) == CapResult(pointers=2, bytes=10)
    assert set(db.scalars(select(StorePointer.key))) == {"new"}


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


def test_one_failing_cap_victim_does_not_stall_the_cap(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache(db, "old", _blob(bkt, b"a" * 10), 10, timedelta(days=3))
    _cache(db, "new", _blob(bkt, b"b" * 10), 10, timedelta(days=1))
    settings_override(mode="server", store={"cache_cap_bytes": 10})
    real = bkt.delete_keys
    bad = index.pointer_index_key("public", "old")

    def _refuse_old(keys: list[str]) -> None:
        if bad in keys:
            raise BucketUnavailableError("refused")
        real(keys)

    monkeypatch.setattr(bkt, "delete_keys", _refuse_old)

    result = apply_cache_cap(db)

    assert (result.pointers, result.bytes) == (1, 10)
    assert set(db.scalars(select(StorePointer.key))) == {"old"}


def test_a_part_keeps_its_own_grace_when_its_chunk_list_goes(
    db: Session, bkt: Bucket
) -> None:
    p1, p2 = _blob(bkt, b"part-one"), _blob(bkt, b"part-two")
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    bkt.write_chunk_list(whole, ChunkList(16, 8, (Part(p1, 8), Part(p2, 8))))
    _cache(db, "small", p1, 8, timedelta(0))
    collect(db, bkt, utcnow())  # the chunk list becomes a candidate, p1 does not

    db.execute(delete(StorePointer))
    db.execute(delete(StoreName))
    db.commit()
    collect(db, bkt, utcnow() + LATER)

    assert bkt.chunk_list(whole) is None
    assert _exists(bkt, p1)


def test_a_failed_parts_delete_leaves_the_parts_for_their_own_pass(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1, p2 = _blob(bkt, b"part-one"), _blob(bkt, b"part-two")
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    bkt.write_chunk_list(whole, ChunkList(16, 8, (Part(p1, 8), Part(p2, 8))))
    real = bkt.delete_keys
    calls: list[list[str]] = []

    def _parts_fail(keys: list[str]) -> None:
        calls.append(keys)
        if len(calls) == 2:
            raise BucketUnavailableError("down")
        real(keys)

    monkeypatch.setattr(bkt, "delete_keys", _parts_fail)
    t0 = utcnow()
    collect(db, bkt, t0)
    collect(db, bkt, t0 + LATER)

    assert bkt.chunk_list(whole) is None
    assert f"chunks/{whole}" in calls[0]
    assert {f"objects/{p1}", f"objects/{p2}"} <= set(calls[1])
    assert _exists(bkt, p1)
    assert _exists(bkt, p2)

    monkeypatch.setattr(bkt, "delete_keys", real)
    collect(db, bkt, t0 + 2 * LATER)
    assert not _exists(bkt, p1)
    assert not _exists(bkt, p2)


def test_retention_keeps_a_version_published_between_its_reads(
    db: Session, bkt: Bucket, at_checkpoint: Any
) -> None:
    settings_override(mode="server", store={"retention_runs": 0, "retention_days": 0})
    project = _project(db, 1)
    _snapshot(db, project, 1, cause=SnapshotCause.RUN)

    def _publish() -> None:
        with new_session() as other:
            other.add(
                StoreSnapshot(
                    project_id=project.id,
                    version=2,
                    base_version=1,
                    cause=SnapshotCause.RUN,
                )
            )
            other.get(Project, project.id).snapshot_version = 2
            other.commit()

    at_checkpoint("store.gc.retention_rows_read", _publish)
    apply_retention(db, utcnow())

    db.expire_all()
    assert db.scalar(select(Project.snapshot_version)) == 2
    assert 2 in _kept(db, project)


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


def test_other_runs_pending_row_survives_commit_and_protects_the_blob(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db)
    a, b = _run(db, project), _run(db, project)
    data = b"shared output"
    digest = _blob(bkt, data)
    request_upload(db, UploadRequest(hash=digest, size=len(data)), a.id)
    request_upload(db, UploadRequest(hash=digest, size=len(data)), b.id)
    write_pointer(db, "out", [StoreFile(path="", hash=digest, size=len(data))], a.id)
    # The cap evicts A's pointer while B is still running.
    db.execute(delete(StorePointer))
    db.execute(delete(StoreName))
    db.commit()
    collect(db, bkt, utcnow())
    collect(db, bkt, utcnow() + LATER)
    assert set(db.scalars(select(StorePendingUpload.run_id))) == {b.id}
    assert _exists(bkt, digest)


def test_a_hub_upload_for_a_run_keeps_a_present_blob_pending(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db)
    run = _run(db, project, delivery=RunDelivery.PENDING)
    digest = _blob(bkt, b"an old orphan the run's snapshot reuses")
    store = HubStore(lambda: nullcontext(db), bkt, project.id, str(run.id))
    assert store.request_upload(digest, 39).state == "present"
    rows = db.scalars(select(StorePendingUpload).filter_by(digest=digest)).all()
    assert [r.run_id for r in rows] == [run.id]


def test_a_pass_runs_the_same_statements_for_any_number_of_pending_rows(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db)
    live = _run(db, project)
    done = _run(db, project, status=RunStatus.FAILED)

    def statements(rows: int, label: str) -> int:
        db.add_all(
            StorePendingUpload(
                digest=hashlib.sha256(f"{label}{i}".encode()).hexdigest(), run_id=r.id
            )
            for r in (live, done)
            for i in range(rows)
        )
        db.commit()
        with captured_statements() as captured:
            collect(db, bkt, utcnow())
        assert set(db.scalars(select(StorePendingUpload.run_id))) == {live.id}
        return len(captured.executed)

    assert statements(3, "few") == statements(300, "many")


def test_a_stale_lookup_does_not_reload_each_row(db: Session, bkt: Bucket) -> None:
    for i in range(20):
        _cache(db, f"tree/f{i}", _blob(bkt, f"x{i}".encode()), 2, timedelta(days=2))
    selects: list[str] = []
    engine = db.get_bind()

    def _count(conn, cursor, statement, *a):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        assert len(lookup_pointer(db, "tree").files) == 20
    finally:
        event.remove(engine, "before_cursor_execute", _count)
    assert len(selects) <= 2, f"{len(selects)} SELECTs for one lookup"


def _stale_candidate(db: Session, digest: str) -> None:
    db.add(StoreGcCandidate(digest=digest, first_unreachable_at=utcnow() - LATER))
    db.commit()


def _candidates(db: Session) -> set[str]:
    db.expire_all()
    return set(db.scalars(select(StoreGcCandidate.digest)))


def test_a_commit_that_claims_first_stops_the_collector_deleting_its_blob(
    db: Session, bkt: Bucket, at_checkpoint: Any
) -> None:
    project = _project(db)
    _run(db, project)
    digest = _blob(bkt, b"claimed before the collector locks")
    collect(db, bkt, utcnow())

    def _claim() -> None:
        with new_session() as other:
            claim_digests(other, bkt, [digest])
            other.commit()

    at_checkpoint("store.gc.digest_before_lock", _claim)

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert _exists(bkt, digest)


def test_a_chunked_commit_claims_the_parts_with_the_blob(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db)
    run = _run(db, project)
    p1, p2 = _blob(bkt, b"part-one"), _blob(bkt, b"part-two")
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    bkt.write_chunk_list(whole, ChunkList(16, 8, (Part(p1, 8), Part(p2, 8))))
    for d in (whole, p1, p2):
        _stale_candidate(db, d)

    request_upload(db, UploadRequest(hash=whole, size=16), run.id)

    assert _candidates(db) == set()


def test_a_completion_between_the_count_and_the_delete_keeps_the_parts(
    db: Session, bkt: Bucket, at_checkpoint: Any
) -> None:
    settings_override(store={"part_size": 8})
    project = _project(db)
    parts = [_blob(bkt, b"part-one"), _blob(bkt, b"part-two")]
    whole = hashlib.sha256(b"part-onepart-two").hexdigest()
    collect(db, bkt, utcnow())

    def _complete() -> None:
        with new_session() as other:
            body = UploadComplete(hash=whole, size=16, parts=parts)
            complete_upload(other, body, project.id)

    at_checkpoint("store.gc.digest_before_lock", _complete)

    result = collect(db, bkt, utcnow() + LATER)

    assert result.deleted == 0
    assert all(_exists(bkt, p) for p in parts)


def test_a_blob_the_collector_deleted_first_is_not_reported_present(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    run = _run(db, project)
    data = b"deleted between the head and the claim"
    digest = _blob(bkt, data)
    real = bkt.head
    seen: list[int] = []

    def _head_then_collect(d: str) -> int | None:
        size = real(d)
        if not seen:
            seen.append(1)
            bkt.delete_keys([f"objects/{digest}"])
        return size

    monkeypatch.setattr(bkt, "head", _head_then_collect)

    result = request_upload(db, UploadRequest(hash=digest, size=len(data)), run.id)

    assert result.state == "single"


def test_a_pointer_commit_removes_the_blobs_candidate_row(
    db: Session, bkt: Bucket
) -> None:
    project = _project(db)
    run = _run(db, project)
    digest = _blob(bkt, b"named by a pointer")
    _stale_candidate(db, digest)

    write_pointer(db, "n", [StoreFile(path="", hash=digest, size=18)], run.id)

    assert _candidates(db) == set()
