"""The archive state machine: a settled run's console becomes one blob."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.database import (
    STORE_JOIN_NAMESPACE,
    OwnerLock,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.errors import (
    NotFoundError,
    TooManyRequestsError,
    UnavailableError,
)
from pypsa_app.backend.models import (
    Run,
    RunLogState,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console import _files
from pypsa_app.backend.services.store import collect
from runner import TailResponse
from tests.support.bucket import FailingBucket, evict_local
from tests.support.fakes.console_tail import FakeTail, LargeTail
from tests.support.log_segments import segment_rows
from tests.support.memory import peak_traced
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

WINDOW = timedelta(hours=24)
TEXT = "".join(f"line {i:02d}\n" for i in range(20))


def _reload(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


def _exists(bucket: Bucket, digest: str) -> bool:
    return bucket.head(digest) is not None


async def test_a_drained_log_is_archived(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    digest = hashlib.sha256(TEXT.encode()).hexdigest()

    assert await console.archive(run.id, FakeTail(TEXT), window=WINDOW) is True

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (RunLogState.ARCHIVED, digest)
    assert _exists(bucket, digest)
    assert not console.local_path(run.id).parent.exists()
    assert console.read(run.id, 0, 1000) == TEXT.encode()
    assert console.tail(run.id, 20) == "line 18\nline 19\n"


async def test_a_run_with_nothing_left_to_archive_is_done(
    db: Session, make_run: Callable[..., Run]
) -> None:
    digest = "0" * 64
    for state in (RunLogState.ARCHIVED, RunLogState.PARTIAL):
        run = make_run(state=state, log_hash=digest)
        # An attempt that died after its claim left the local file behind.
        _files.append(run.id, "left behind\n")

        assert await console.archive(run.id, FakeTail("other\n"), window=WINDOW), state

        assert not console.local_path(run.id).parent.exists(), state
        run = _reload(db, run)
        assert (run.log_state, run.log_hash) == (state, digest)

    assert await console.archive(uuid.uuid4(), None, window=WINDOW) is True


async def test_an_unfinished_log_is_retried_inside_the_window_and_partial_past_it(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    for name, local, tail in [
        ("unavailable", "some\n", FakeTail(raises=UnavailableError("down"))),
        ("still running", "", FakeTail("some\n", exited=False)),
    ]:
        run = make_run()
        console.append(run.id, local)
        assert await console.archive(run.id, tail, window=WINDOW) is False, name
        assert _reload(db, run).log_state is RunLogState.ARCHIVING, name
        assert console.local_path(run.id).read_bytes() == b"some\n", name

        old = make_run(age=timedelta(days=2))
        console.append(old.id, local)
        assert await console.archive(old.id, tail, window=WINDOW) is True, name
        old = _reload(db, old)
        assert old.log_state is RunLogState.PARTIAL, name
        assert old.log_hash == hashlib.sha256(b"some\n").hexdigest(), name
        assert console.tail(old.id, 100) == "some\n", name


async def test_a_run_without_output_is_lost_when_it_started_and_none_otherwise(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    old = timedelta(days=2)
    gone = FakeTail(raises=NotFoundError("gone"))
    down = FakeTail(raises=UnavailableError("down"))
    for name, started, age, tail, state in [
        ("read to the end", True, timedelta(0), FakeTail(""), RunLogState.NONE),
        ("job gone", True, timedelta(0), gone, RunLogState.LOST),
        ("backend gone", True, timedelta(0), None, RunLogState.LOST),
        ("down past the window", True, old, down, RunLogState.LOST),
        ("never started, gone", False, timedelta(0), None, RunLogState.NONE),
        ("never started, down", False, old, down, RunLogState.NONE),
    ]:
        run = make_run(started=started, age=age)
        await console.archive(run.id, tail, window=WINDOW)
        run = _reload(db, run)
        assert (run.log_state, run.log_hash) == (state, None), name


async def test_chunks_read_before_a_failure_are_kept(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    for error, age in [
        (UnavailableError("down"), timedelta(days=2)),
        (NotFoundError("gone"), timedelta(0)),
    ]:
        run = make_run(age=age)
        _, first = _full_then(error)

        await console.archive(run.id, first, window=WINDOW)

        kept = console.read(run.id, 0, 2 * console.TAIL_LIMIT)
        assert kept == b"x" * console.TAIL_LIMIT, error
        assert _reload(db, run).log_state is RunLogState.PARTIAL, error


async def test_the_drain_continues_from_the_local_file(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    console.append(run.id, TEXT[:30])

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert _exists(bucket, run.log_hash)


async def test_a_backend_gone_archives_the_local_file_as_partial(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    # Nothing shows the local log reached the end, so it may be a prefix.
    run = make_run()
    console.append(run.id, "kept\n")

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)
    assert _reload(db, run).log_state is RunLogState.PARTIAL

    other = make_run()
    console.append(other.id, "no backend\n")
    await console.archive(other.id, None, window=WINDOW)
    assert _reload(db, other).log_state is RunLogState.PARTIAL


async def test_a_log_the_monitor_drained_to_the_end_is_archived_without_a_tail(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    console.append(run.id, "whole\n", cursor=6, complete=True)

    await console.archive(run.id, None, window=WINDOW)

    assert _reload(db, run).log_state is RunLogState.ARCHIVED


def _full_then(error: Exception) -> tuple[FakeTail, Callable[[int, int], Any]]:
    """A tail that serves one full chunk of more pending output, then raises."""
    tail = FakeTail("x" * console.TAIL_LIMIT + "rest\n")

    async def call(offset: int, limit: int) -> TailResponse:
        if tail.calls:
            raise error
        return await tail(offset, limit)

    return tail, call


async def test_without_a_bucket_the_log_stays_local(
    db: Session, make_run: Callable[..., Run]
) -> None:
    # The postgres leg runs in server mode, which installs a store bucket.
    bucket_client.install(None)
    run = make_run()

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (RunLogState.LOCAL, None)
    assert console.local_path(run.id).read_text() == TEXT


async def test_a_log_the_collector_deleted_before_the_claim_is_uploaded_again(
    db: Session, bucket: Bucket, at_checkpoint: Any, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    digest = hashlib.sha256(TEXT.encode()).hexdigest()
    # The collector wins the race once, after the upload and before the claim.
    at_checkpoint(
        "runs.console.archive.log_uploaded",
        lambda: bucket.delete_keys([f"objects/{digest}"]),
    )

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    assert _exists(bucket, digest)
    assert _reload(db, run).log_hash == digest


async def test_segments_and_a_deleted_local_file_compact_to_the_backend_console(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    digests = segmented(run, TEXT[:40], TEXT[40:100])

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert console.read(run.id, 0, 10_000) == TEXT.encode()
    assert segment_rows(db, run.id) == []

    # The segment blobs are garbage now, the archive is not.
    collect(db, bucket, utcnow())
    collect(db, bucket, utcnow() + timedelta(days=2))
    assert all(not _exists(bucket, d) for d in digests)
    assert _exists(bucket, run.log_hash)


async def test_a_local_file_covering_the_segments_is_drained_from_its_end(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    segmented(run, TEXT[:40], unlink=False)
    console.append(run.id, TEXT[40:60])

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert segment_rows(db, run.id) == []


async def test_a_segment_flushed_after_archiving_is_rejected_and_collected(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run(state=RunLogState.LIVE)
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
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    segmented(run, TEXT[:40], TEXT[40:100])

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()
    assert segment_rows(db, run.id) == []

    other = make_run(state=RunLogState.LIVE)
    segmented(other, TEXT[:40])
    await console.archive(other.id, None, window=WINDOW)
    assert _reload(db, other).log_state is RunLogState.PARTIAL


async def test_a_gap_ends_the_trusted_prefix_and_the_backend_fills_in(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    segmented(run, TEXT[:40], TEXT[40:100])
    rows = segment_rows(db, run.id)
    rows[1].offset += 5
    db.commit()

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()
    assert segment_rows(db, run.id) == []


async def test_a_retry_after_a_rebuild_still_gives_partial_when_the_backend_is_gone(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    segmented(run, TEXT[:40], TEXT[40:100])

    done = await console.archive(
        run.id, FakeTail(raises=UnavailableError("down")), window=WINDOW
    )
    assert done is False
    assert len(console.read(run.id, 0, 10_000)) == 100
    assert len(segment_rows(db, run.id)) == 2

    done = await console.archive(
        run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW
    )

    assert done is True
    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()


async def test_a_failed_segment_fetch_propagates_and_keeps_the_segments(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    evict_local(segmented(run, TEXT[:40], TEXT[40:100]))
    bucket_client.install(FailingBucket(bucket, "head_blob", message="timeout"))

    gone = FakeTail(raises=NotFoundError("gone"))
    with pytest.raises(OSError, match="timeout"):
        await console.archive(run.id, gone, window=WINDOW)

    assert _reload(db, run).log_state is RunLogState.ARCHIVING
    assert len(segment_rows(db, run.id)) == 2


async def test_a_local_log_covering_the_segments_fetches_no_segment_blob(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    digests = segmented(run, TEXT[:40], TEXT[40:100], unlink=False)
    evict_local(digests)
    bucket_client.install(
        FailingBucket(bucket, "head_blob", digests=digests, message="timeout")
    )

    await console.archive(run.id, FakeTail(raises=NotFoundError("gone")), window=WINDOW)

    assert _reload(db, run).log_hash == hashlib.sha256(TEXT[:100].encode()).hexdigest()


async def test_a_segment_blob_missing_from_the_bucket_ends_the_prefix(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    digests = segmented(run, TEXT[:40])
    evict_local(digests)
    bucket.delete_keys([f"objects/{d}" for d in digests])

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()


async def test_a_local_log_regrown_after_a_delete_is_not_cut_and_archive_rebuilds(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    segmented(run, TEXT[:40])
    # The monitor keeps appending from its backend offset into a fresh file.
    console.append(run.id, TEXT[60:160], offset=60)

    assert console.flush_segment(run.id) == 40
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [(0, 40)]

    await console.archive(run.id, FakeTail(TEXT), window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert run.log_hash == hashlib.sha256(TEXT.encode()).hexdigest()


async def test_a_local_log_rebuilt_from_offset_0_keeps_being_cut(
    db: Session,
    bucket: Bucket,
    make_run: Callable[..., Run],
    segmented: Callable[..., list[str]],
) -> None:
    run = make_run(state=RunLogState.LIVE)
    segmented(run, TEXT[:40])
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


async def test_a_degraded_drain_stays_partial_across_a_failed_upload(
    db: Session,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    make_run: Callable[..., Run],
) -> None:
    run = make_run(age=timedelta(days=2))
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
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    tail, first = _full_then(UnavailableError("down"))
    assert await console.archive(run.id, first, window=WINDOW) is False

    assert await console.archive(run.id, tail, window=WINDOW) is True

    run = _reload(db, run)
    assert run.log_state is RunLogState.ARCHIVED
    assert console.read(run.id, console.TAIL_LIMIT, 100) == b"rest\n"


async def test_a_live_chatty_backend_does_not_hold_the_archive(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()

    async def tail(offset: int, limit: int) -> TailResponse:
        await asyncio.sleep(0)
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + limit,
            data="x" * limit,
            exited=False,
            filled=True,
        )

    done = await asyncio.wait_for(console.archive(run.id, tail, window=WINDOW), 3)

    assert done is False
    assert _reload(db, run).log_state is RunLogState.ARCHIVING


def _raw_tail(data: bytes, *, exited: bool = True) -> Callable[[int, int], Any]:
    """A backend tail over raw bytes, decoding with replacement like the runner."""

    async def tail(offset: int, limit: int) -> TailResponse:
        piece = data[offset : offset + limit]
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + len(piece),
            data=piece.decode("utf-8", errors="replace"),
            exited=exited,
            filled=len(piece) >= limit,
        )

    return tail


async def test_invalid_utf8_does_not_shift_the_resume_offset(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    # Two backend bytes the backend replaces with U+FFFD, four bytes in the local log.
    assert (
        await console.archive(run.id, _raw_tail(b"\xff\n", exited=False), window=WINDOW)
        is False
    )
    assert (
        await console.archive(run.id, _raw_tail(b"\xff\nBC\n"), window=WINDOW) is True
    )

    assert console.read(run.id, 0, 1000) == "�\nBC\n".encode()


async def test_a_rebuild_that_dies_before_its_cursor_keeps_it_on_retry(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run(state=RunLogState.LIVE)
    tail = _raw_tail(b"\xff\nBC\n")
    # The monitor drained the first two backend bytes as four local ones.
    console.append(run.id, "�\n", offset=0, cursor=2)
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()

    # A directory at the cursor marker's temp path fails the cursor write.
    blocker = _files.run_dir(run.id) / "stdout.tmp"
    blocker.mkdir()
    with pytest.raises(IsADirectoryError):
        await console.archive(run.id, tail, window=WINDOW)
    blocker.rmdir()

    await console.archive(run.id, tail, window=WINDOW)

    assert console.read(run.id, 0, 1000) == "�\nBC\n".encode()


async def test_a_regrown_log_without_segments_or_backend_is_kept(
    db: Session, make_run: Callable[..., Run]
) -> None:
    bucket_client.install(None)
    run = make_run(state=RunLogState.LIVE)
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
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run(state=RunLogState.LIVE)
    console.append(run.id, "second\n", offset=6, cursor=13, complete=True)

    await console.archive(run.id, None, window=WINDOW)

    run = _reload(db, run)
    assert run.log_state is RunLogState.PARTIAL
    assert run.log_hash == hashlib.sha256(b"second\n").hexdigest()


async def test_a_chunked_archive_upload_locks_the_runs_project(
    db: Session, make_run: Callable[..., Run], bucket: Bucket, monkeypatch
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")
    run = make_run()
    settings_override(store={"part_size": 16})
    monkeypatch.setattr("time.sleep", lambda _: None)

    with new_session() as holder:
        lock = OwnerLock(STORE_JOIN_NAMESPACE, run.project_id)
        assert try_advisory_xact_lock(holder, lock)
        with pytest.raises(TooManyRequestsError):
            await console.archive(run.id, FakeTail(TEXT), window=WINDOW)


CAPPED = (
    b"x" * 4096
    + b"\n[pypsa-app] Console output stops here: the run reached the limit of 4096"
    + b" bytes. Later output is not kept.\n"
)


async def test_a_capped_log_is_archived_as_partial(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    settings_override(runs={"log_max_bytes": 4096})
    run = make_run()

    assert await console.archive(run.id, FakeTail("x" * 5000), window=WINDOW) is True

    run = _reload(db, run)
    assert (run.log_state, run.log_hash) == (
        RunLogState.PARTIAL,
        hashlib.sha256(CAPPED).hexdigest(),
    )
    assert console.read(run.id, 0, 10_000) == CAPPED


async def test_a_capped_log_rebuilt_from_segments_stays_capped(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    settings_override(runs={"log_max_bytes": 4096})
    run = make_run()
    console.append(run.id, "x" * 5000, cursor=5000)
    console.flush_segment(run.id)
    console.delete(run.id)
    # A raised limit does not reopen the log.
    settings_override(runs={"log_max_bytes": 8192})
    tail = FakeTail("x" * 6000)

    assert await console.archive(run.id, tail, window=WINDOW) is True

    assert _reload(db, run).log_state is RunLogState.PARTIAL
    assert console.read(run.id, 0, 10_000) == CAPPED
    assert tail.calls == []


@pytest.mark.slow
async def test_a_2_gb_console_is_read_only_up_to_the_limit(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    settings_override(runs={"log_max_bytes": 1 << 20})
    run = make_run()
    tail = LargeTail(2 << 30)

    with peak_traced() as peak:
        assert await console.archive(run.id, tail, window=WINDOW) is True

    assert _reload(db, run).log_state is RunLogState.PARTIAL
    stored = console.read(run.id, 0, 2 << 20)
    notice = (
        b"\n[pypsa-app] Console output stops here: the run reached the limit of"
        b" 1048576 bytes. Later output is not kept.\n"
    )
    assert stored == b"x" * (1 << 20) + notice
    # 16 chunks fill the log, the next one caps it.
    assert len(tail.calls) == 17
    assert peak.bytes < 32 * 1024 * 1024
