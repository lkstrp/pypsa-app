"""The archive state machine: a settled run's console becomes one blob."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.models import (
    Project,
    Run,
    RunLogState,
    RunStatus,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console import _files
from pypsa_app.backend.services.store import collect
from runner import TailResponse
from tests.support.bucket import FailingBucket, evict_local
from tests.support.fakes.console_tail import FakeTail
from tests.support.log_segments import segment_rows

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

WINDOW = timedelta(hours=24)
TEXT = "".join(f"line {i:02d}\n" for i in range(20))


def _run(
    db: Session,
    *,
    started: bool = True,
    age: timedelta = timedelta(0),
    state: RunLogState | None = None,
) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
    db.add(project)
    db.flush()
    now = utcnow()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="x",
        status=RunStatus.COMPLETED,
        started_at=now - age if started else None,
        completed_at=now - age,
        log_state=state,
    )
    db.add(run)
    db.commit()
    return run


def _reload(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


def _exists(bucket: Bucket, digest: str) -> bool:
    return bucket.head(digest) is not None


async def test_a_drained_log_is_archived(db: Session, bucket: Bucket) -> None:
    run = _run(db)
    digest = hashlib.sha256(TEXT.encode()).hexdigest()

    assert await console.archive(run.id, FakeTail(TEXT), window=WINDOW) is True

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (RunLogState.ARCHIVED, digest)
    assert _exists(bucket, digest)
    assert not console.local_path(run.id).parent.exists()
    assert console.read(run.id, 0, 1000) == TEXT.encode()
    assert console.tail(run.id, 20) == "line 18\nline 19\n"


async def test_the_drain_continues_from_the_local_file(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    console.append(run.id, TEXT[:30])

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert _exists(bucket, run.log_hash)


async def test_a_backend_gone_archives_the_local_file_as_partial(
    db: Session, bucket: Bucket
) -> None:
    # Nothing shows the local log reached the end, so it may be a prefix.
    run = _run(db)
    console.append(run.id, "kept\n")

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)
    assert _reload(db, run).log_state is RunLogState.PARTIAL

    other = _run(db)
    console.append(other.id, "no backend\n")
    await console.archive(other.id, None, window=WINDOW)
    assert _reload(db, other).log_state is RunLogState.PARTIAL


async def test_a_log_the_monitor_drained_to_the_end_is_archived_without_a_tail(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    console.append(run.id, "whole\n", cursor=6, complete=True)

    await console.archive(run.id, None, window=WINDOW)

    assert _reload(db, run).log_state is RunLogState.ARCHIVED


async def test_unavailable_past_the_window_archives_a_partial_log(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, age=timedelta(days=2))
    console.append(run.id, "some\n")

    done = await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )

    assert done is True
    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash is not None
    assert console.tail(run.id, 100) == "some\n"


async def test_chunks_read_before_the_backend_fails_are_kept(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, age=timedelta(days=2))
    first = "x" * console.TAIL_LIMIT
    tail = FakeTail(first + "rest\n")
    calls = 0

    async def fails_after_one(offset: int, limit: int) -> TailResponse:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise UnavailableError("down")
        return await tail(offset, limit)

    await console.archive(run.id, fails_after_one, window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert console.read(run.id, 0, 2 * console.TAIL_LIMIT) == first.encode()


async def test_unavailable_past_the_window_with_nothing_is_lost(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, age=timedelta(days=2))

    await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (RunLogState.LOST, None)


async def test_unavailable_inside_the_window_retries_later(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    console.append(run.id, "some\n")

    done = await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )

    assert done is False
    assert _reload(db, run).log_state is RunLogState.ARCHIVING
    assert console.local_path(run.id).read_bytes() == b"some\n"


async def test_a_started_run_whose_backend_is_gone_with_nothing_is_lost(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)
    assert _reload(db, run).log_state is RunLogState.LOST

    other = _run(db)
    await console.archive(other.id, None, window=WINDOW)
    assert _reload(db, other).log_state is RunLogState.LOST

    never = _run(db, started=False)
    await console.archive(never.id, None, window=WINDOW)
    assert _reload(db, never).log_state is RunLogState.NONE


async def test_a_run_that_never_started_and_has_no_output_is_none(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, started=False, age=timedelta(days=2))

    await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )

    assert _reload(db, run).log_state is RunLogState.NONE


async def test_no_output_is_none(db: Session, bucket: Bucket) -> None:
    run = _run(db)

    await console.archive(run.id, FakeTail(""), window=WINDOW)

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (RunLogState.NONE, None)


async def test_without_a_bucket_the_log_stays_local(db: Session) -> None:
    # The postgres leg runs in server mode, which installs a store bucket.
    bucket_client.install(None)
    run = _run(db)

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (RunLogState.LOCAL, None)
    assert console.local_path(run.id).read_text() == TEXT


async def test_a_second_call_is_a_no_op(db: Session, bucket: Bucket) -> None:
    run = _run(db)
    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)
    digest = _reload(db, run).log_hash

    done = await console.archive(run.id, FakeTail("other\n"), window=WINDOW)

    run = _reload(db, run)
    assert done is True
    assert (run.log_state, run.log_hash) == (RunLogState.ARCHIVED, digest)
    assert not console.local_path(run.id).parent.exists()


async def test_a_missing_run_is_done(db: Session) -> None:
    assert await console.archive(uuid.uuid4(), None, window=WINDOW) is True


async def test_a_log_the_collector_deleted_before_the_claim_is_uploaded_again(
    db: Session, bucket: Bucket, at_checkpoint: Any
) -> None:
    run = _run(db)
    digest = hashlib.sha256(TEXT.encode()).hexdigest()
    # The collector wins the race once, after the upload and before the claim.
    at_checkpoint(
        "runs.console.archive.log_uploaded",
        lambda: bucket.delete_keys([f"objects/{digest}"]),
    )

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    assert _exists(bucket, digest)
    assert _reload(db, run).log_hash == digest


def _segmented(db: Session, run: Run, *parts: str) -> list[str]:
    """Cut one segment per part and return the segment digests."""
    for part in parts:
        console.append(run.id, part)
        console.flush_segment(run.id)
    return [r.digest for r in segment_rows(db, run.id)]


async def test_segments_and_a_deleted_local_file_compact_to_the_backend_console(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40], TEXT[40:100])
    console.local_path(run.id).unlink()

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert console.read(run.id, 0, 10_000) == TEXT.encode()
    assert segment_rows(db, run.id) == []


async def test_a_local_file_covering_the_segments_is_drained_from_its_end(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40])
    console.append(run.id, TEXT[40:60])

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert segment_rows(db, run.id) == []


async def test_a_segment_flushed_after_archiving_is_rejected_and_collected(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    console.append(run.id, "late\n")
    await console.archive(run.id, None, window=WINDOW)
    # A write that raced the archive's lock: append itself now drops it.
    _files.append(run.id, "later\n")
    run = _reload(db, run)
    run.log_state = RunLogState.ARCHIVING
    db.commit()

    console.flush_segment(run.id)

    assert segment_rows(db, run.id) == []
    late = hashlib.sha256(b"later\n").hexdigest()
    assert _exists(bucket, late)
    collect(db, bucket, utcnow())
    collect(db, bucket, utcnow() + timedelta(days=2))
    assert not _exists(bucket, late)


async def test_a_gone_backend_with_segments_and_no_local_file_is_partial(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40], TEXT[40:100])
    console.local_path(run.id).unlink()

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()
    assert segment_rows(db, run.id) == []

    other = _run(db, state=RunLogState.LIVE)
    _segmented(db, other, TEXT[:40])
    console.local_path(other.id).unlink()
    await console.archive(other.id, None, window=WINDOW)
    assert _reload(db, other).log_state is RunLogState.PARTIAL


async def test_a_gap_ends_the_trusted_prefix_and_the_backend_fills_in(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40], TEXT[40:100])
    rows = segment_rows(db, run.id)
    rows[1].offset += 5
    db.commit()
    console.local_path(run.id).unlink()

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert segment_rows(db, run.id) == []


async def test_unavailable_inside_the_window_keeps_the_segments(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40])
    console.local_path(run.id).unlink()

    done = await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )

    assert done is False
    assert len(segment_rows(db, run.id)) == 1


async def test_segment_blobs_are_collected_after_compaction_but_the_archive_stays(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    digests = _segmented(db, run, TEXT[:40], TEXT[40:100])
    console.local_path(run.id).unlink()

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    archived = _reload(db, run).log_hash
    collect(db, bucket, utcnow())
    collect(db, bucket, utcnow() + timedelta(days=2))
    assert all(not _exists(bucket, d) for d in digests)
    assert _exists(bucket, archived)


async def test_a_retry_after_a_rebuild_still_gives_partial_when_the_backend_is_gone(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40], TEXT[40:100])
    console.local_path(run.id).unlink()

    done = await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )
    assert done is False
    assert len(console.read(run.id, 0, 10_000)) == 100

    done = await console.archive(
        run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW
    )

    assert done is True
    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()


async def test_a_failed_segment_fetch_propagates_and_keeps_the_segments(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    evict_local(_segmented(db, run, TEXT[:40], TEXT[40:100]))
    console.local_path(run.id).unlink()
    bucket_client.install(FailingBucket(bucket, "head_blob", message="timeout"))

    gone = FakeTail(raises=NotFoundError("gone"))
    with pytest.raises(OSError, match="timeout"):
        await console.archive(run.id, gone, window=WINDOW)

    assert _reload(db, run).log_state is RunLogState.ARCHIVING
    assert len(segment_rows(db, run.id)) == 2


async def test_a_local_log_covering_the_segments_fetches_no_segment_blob(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    digests = _segmented(db, run, TEXT[:40], TEXT[40:100])
    evict_local(digests)
    bucket_client.install(
        FailingBucket(bucket, "head_blob", digests=digests, message="timeout")
    )

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)

    assert _reload(db, run).log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()


async def test_a_segment_blob_missing_from_the_bucket_ends_the_prefix(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    digests = _segmented(db, run, TEXT[:40])
    evict_local(digests)
    bucket.delete_keys([f"objects/{d}" for d in digests])
    console.local_path(run.id).unlink()

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()


async def test_a_local_log_regrown_after_a_delete_is_not_cut_and_archive_rebuilds(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40])
    console.local_path(run.id).unlink()
    # The monitor keeps appending from its backend offset into a fresh file.
    console.append(run.id, TEXT[60:160], offset=60)

    assert console.flush_segment(run.id) == 40
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [(0, 40)]

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()


async def test_a_local_log_rebuilt_from_offset_0_keeps_being_cut(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    _segmented(db, run, TEXT[:40])
    console.local_path(run.id).unlink()
    # An adopting worker without the file drains the backend from 0 again.
    console.append(run.id, TEXT[:100], offset=0)

    assert console.flush_segment(run.id) == 100
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [
        (0, 40),
        (40, 60),
    ]

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)

    run = _reload(db, run)
    # No drain read the end, so the log may be a prefix.
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()


async def test_a_backend_gone_after_a_full_chunk_archives_a_partial_log(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    first = "x" * console.TAIL_LIMIT
    tail = FakeTail(first + "rest\n")

    async def gone_after_one(offset: int, limit: int) -> TailResponse:
        if tail.calls:
            raise NotFoundError("gone")
        return await tail(offset, limit)

    await console.archive(run.id, gone_after_one, window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert console.read(run.id, 0, 2 * console.TAIL_LIMIT) == first.encode()


@pytest.mark.parametrize("state", [RunLogState.ARCHIVED, RunLogState.PARTIAL])
async def test_a_retry_after_the_claim_drops_the_leftover_local_file(
    db: Session, state: RunLogState
) -> None:
    run = _run(db, state=state)
    console.append(run.id, "left behind\n")

    assert await console.archive(run.id, None, window=WINDOW) is True

    assert not console.local_path(run.id).parent.exists()
    assert _reload(db, run).log_state is state


async def test_a_short_chunk_from_a_live_job_retries_inside_the_window(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)

    done = await console.archive(
        run.id, FakeTail("still going\n", exited=False), window=WINDOW
    )

    assert done is False
    assert _reload(db, run).log_state is RunLogState.ARCHIVING
    assert console.local_path(run.id).read_bytes() == b"still going\n"


async def test_a_job_still_live_past_the_window_archives_a_partial_log(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, age=timedelta(days=2))

    done = await console.archive(
        run.id, FakeTail("still going\n", exited=False), window=WINDOW
    )

    assert done is True
    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert console.tail(run.id, 100) == "still going\n"


def _full_then(error: Exception) -> tuple[FakeTail, Callable[[int, int], Any]]:
    """A tail that serves one full chunk of more pending output, then raises."""
    tail = FakeTail("x" * console.TAIL_LIMIT + "rest\n")

    async def call(offset: int, limit: int) -> TailResponse:
        if tail.calls:
            raise error
        return await tail(offset, limit)

    return tail, call


async def test_a_retry_after_a_degraded_drain_archives_a_partial_log(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    _, first = _full_then(UnavailableError("down"))
    assert await console.archive(run.id, first, window=WINDOW) is False

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)

    assert _reload(db, run).log_state is RunLogState.PARTIAL


async def test_a_degraded_drain_stays_partial_across_a_failed_upload(
    db: Session, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, age=timedelta(days=2))
    _, first = _full_then(UnavailableError("down"))

    def fail(*_a: Any, **_k: Any) -> None:
        msg = "bucket down"
        raise RuntimeError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(bucket, "head_blob", fail)
        with pytest.raises(RuntimeError):
            await console.archive(run.id, first, window=WINDOW)
    await console.archive(run.id, None, window=WINDOW)

    assert _reload(db, run).log_state is RunLogState.PARTIAL


async def test_a_drain_that_reaches_the_end_clears_a_degraded_attempt(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    tail, first = _full_then(UnavailableError("down"))
    assert await console.archive(run.id, first, window=WINDOW) is False

    assert await console.archive(run.id, tail, window=WINDOW) is True

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert console.read(run.id, console.TAIL_LIMIT, 100) == b"rest\n"


async def test_a_live_chatty_backend_does_not_hold_the_archive(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)

    async def tail(offset: int, limit: int) -> TailResponse:
        await asyncio.sleep(0)
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + limit,
            data="x" * limit,
            exited=False,
        )

    done = await asyncio.wait_for(console.archive(run.id, tail, window=WINDOW), 3)

    assert done is False
    assert _reload(db, run).log_state is RunLogState.ARCHIVING


async def test_invalid_utf8_does_not_shift_the_resume_offset(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    # Two backend bytes the backend replaces with U+FFFD, four bytes in the local log.
    state: dict[str, Any] = {"data": b"\xff\n", "exited": False}

    async def tail(offset: int, limit: int) -> TailResponse:
        piece = state["data"][offset : offset + limit]
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + len(piece),
            data=piece.decode("utf-8", errors="replace"),
            exited=state["exited"],
        )

    assert await console.archive(run.id, tail, window=WINDOW) is False
    state["data"] += b"BC\n"
    state["exited"] = True
    assert await console.archive(run.id, tail, window=WINDOW) is True

    assert console.read(run.id, 0, 1000) == "�\nBC\n".encode()


async def test_a_rebuild_from_segments_keeps_the_backend_cursor(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    data = b"\xff\nBC\n"

    async def tail(offset: int, limit: int) -> TailResponse:
        piece = data[offset : offset + limit]
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + len(piece),
            data=piece.decode("utf-8", errors="replace"),
            exited=True,
        )

    # The monitor drained the first two backend bytes as four local ones.
    console.append(run.id, "�\n", offset=0, cursor=2)
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()

    await console.archive(run.id, tail, window=WINDOW)

    assert console.read(run.id, 0, 1000) == "�\nBC\n".encode()


async def test_a_rebuild_that_dies_before_its_cursor_keeps_it_on_retry(
    db: Session, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    data = b"\xff\nBC\n"

    async def tail(offset: int, limit: int) -> TailResponse:
        piece = data[offset : offset + limit]
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + len(piece),
            data=piece.decode("utf-8", errors="replace"),
            exited=True,
        )

    console.append(run.id, "�\n", offset=0, cursor=2)
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()

    def crash(*_a: object, **_k: object) -> None:
        msg = "worker stopped"
        raise RuntimeError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(_files, "set_cursor", crash)
        with pytest.raises(RuntimeError):
            await console.archive(run.id, tail, window=WINDOW)

    await console.archive(run.id, tail, window=WINDOW)

    assert console.read(run.id, 0, 1000) == "�\nBC\n".encode()


async def test_a_regrown_log_without_segments_or_backend_is_kept(db: Session) -> None:
    bucket_client.install(None)
    run = _run(db, state=RunLogState.LIVE)
    console.append(run.id, "first\n", offset=0, cursor=6)
    console.local_path(run.id).unlink()
    console.append(run.id, "second\n", offset=6, cursor=13, complete=True)

    # The backend is gone by archival.
    await console.archive(run.id, None, window=WINDOW)

    run = _reload(db, run)
    assert run.log_state == RunLogState.LOCAL
    assert console.local_path(run.id).read_text() == "second\n"
    assert console.read(run.id, 0, 1000) == b"second\n"


async def test_a_regrown_log_without_segments_or_backend_is_partial(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db, state=RunLogState.LIVE)
    console.append(run.id, "second\n", offset=6, cursor=13, complete=True)

    await console.archive(run.id, None, window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(b"second\n").hexdigest()
