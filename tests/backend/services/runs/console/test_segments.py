"""Live log segments: cutting them, stitching reads over them, resetting them."""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import event, select

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.models import Project, Run, RunLogSegment, RunLogState, RunStatus
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console import _files
from tests.support.bucket import FailingBucket, evict_local
from tests.support.hubstore import hub_bucket
from tests.support.log_segments import segment_rows
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

FIRST = "".join(f"line {i:02d}\n" for i in range(10))
SECOND = "".join(f"more {i:02d}\n" for i in range(10))


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path)})


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    yield from hub_bucket(monkeypatch)


@pytest.fixture
def run(db: Session) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="x", status=RunStatus.RUNNING
    )
    db.add(run)
    db.commit()
    return run


def _segments(db: Session, run: Run) -> list[tuple[int, int, int]]:
    return [(r.seq, r.offset, r.length) for r in segment_rows(db, run.id)]


def test_flush_cuts_the_unsegmented_tail(db: Session, run: Run, bucket: Bucket) -> None:
    console.append(run.id, FIRST)
    assert console.flush_segment(run.id) == len(FIRST)
    console.append(run.id, SECOND)
    end = len(FIRST) + len(SECOND)

    assert console.flush_segment(run.id) == end
    assert _segments(db, run) == [(1, 0, len(FIRST)), (2, len(FIRST), len(SECOND))]
    digest = db.scalars(
        select(RunLogSegment.digest).where(RunLogSegment.seq == 2)
    ).one()
    assert digest == hashlib.sha256(SECOND.encode()).hexdigest()
    assert bucket.head(digest) is not None
    assert not list(console.local_path(run.id).parent.glob("*.tmp"))


def test_flush_with_nothing_new_is_a_no_op(
    db: Session, run: Run, bucket: Bucket
) -> None:
    assert console.flush_segment(run.id) == 0
    console.append(run.id, FIRST)
    console.flush_segment(run.id)

    assert console.flush_segment(run.id) == len(FIRST)
    assert len(_segments(db, run)) == 1


def test_stitched_reads_equal_the_local_file(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)
    console.append(run.id, SECOND)
    console.flush_segment(run.id)
    whole = (FIRST + SECOND).encode()
    spans = [(0, 1000), (len(FIRST) - 5, 12), (3, 4), (len(whole) - 4, 100)]
    local = [console.read(run.id, o, n) for o, n in spans]
    local_tail = [console.tail(run.id, n) for n in (30, 1000, len(whole))]

    console.local_path(run.id).unlink()

    assert [console.read(run.id, o, n) for o, n in spans] == local
    assert local[1] == whole[len(FIRST) - 5 : len(FIRST) + 7]
    assert [console.tail(run.id, n) for n in (30, 1000, len(whole))] == local_tail


def test_a_deleted_local_file_reads_the_segmented_prefix(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)
    console.append(run.id, SECOND)  # never cut

    console.local_path(run.id).unlink()

    assert console.read(run.id, 0, 10_000) == FIRST.encode()


def test_a_gap_ends_the_stitched_prefix(db: Session, run: Run, bucket: Bucket) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)
    console.append(run.id, SECOND)
    console.flush_segment(run.id)
    db.execute(
        RunLogSegment.__table__.update().where(RunLogSegment.seq == 1).values(offset=5)
    )
    db.commit()
    console.local_path(run.id).unlink()

    assert console.read(run.id, 0, 10_000) == b""


def test_reads_of_a_regrown_local_log_serve_the_segments(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()
    # The monitor keeps appending from its backend offset into a fresh file.
    console.append(run.id, SECOND, offset=len(FIRST))

    assert console.read(run.id, 0, 10_000) == FIRST.encode()
    assert console.tail(run.id, 10_000) == FIRST


def _block_cursor_writes(run_id: uuid.UUID) -> None:
    """Make every cursor marker write fail: a directory sits at its temp path."""
    (_files.run_dir(run_id) / "stdout.tmp").mkdir(parents=True)


def test_a_regrown_log_stays_marked_when_a_write_dies_after_its_bytes(
    run: Run,
) -> None:
    # An existing cursor skips the marker write before the bytes, so the write
    # dies after them.
    _files.run_dir(run.id).mkdir(parents=True)
    (_files.run_dir(run.id) / "stdout.offset").write_text("0 0")
    _block_cursor_writes(run.id)
    end = len(FIRST) + len(SECOND)

    with pytest.raises(IsADirectoryError):
        console.append(run.id, SECOND, offset=len(FIRST), cursor=end)

    assert _files.size(run.id) == len(SECOND.encode())
    assert _files.was_regrown(run.id)


def test_a_failed_regrown_write_drops_the_mark(run: Run) -> None:
    # Without a cursor yet, the marker write before the bytes dies.
    _block_cursor_writes(run.id)
    end = len(FIRST) + len(SECOND)

    with pytest.raises(IsADirectoryError):
        console.append(run.id, SECOND, offset=len(FIRST), cursor=end)

    assert _files.size(run.id) == 0
    assert not _files.was_regrown(run.id)


def test_flush_after_archiving_inserts_no_row(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    run.log_state = RunLogState.ARCHIVING
    db.commit()

    assert console.flush_segment(run.id) == 0
    assert _segments(db, run) == []
    assert not list(console.local_path(run.id).parent.glob("*.tmp"))


def test_reset_drops_the_rows_and_the_file(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)

    console.reset(run.id)

    assert _segments(db, run) == []
    assert not console.local_path(run.id).exists()


def test_without_a_bucket_nothing_is_cut(db: Session, run: Run) -> None:
    # The postgres leg runs in server mode, which installs a store bucket.
    bucket_client.install(None)
    console.append(run.id, FIRST)

    assert console.flush_segment(run.id) == 0
    assert _segments(db, run) == []


def test_a_read_fetches_only_the_segments_it_overlaps(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)
    console.append(run.id, SECOND)
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()
    first = hashlib.sha256(FIRST.encode()).hexdigest()
    evict_local([first])
    bucket.delete_keys([f"objects/{first}"])

    # Neither read overlaps the first segment, so its lost blob never matters.
    assert console.read(run.id, len(FIRST) + 1, 4) == SECOND.encode()[1:5]
    assert console.tail(run.id, 10) == "more 09\n"


def test_a_cut_loads_only_the_last_segment_row(
    db: Session, run: Run, bucket: Bucket
) -> None:
    for text in (FIRST, SECOND, FIRST):
        console.append(run.id, text)
        console.flush_segment(run.id)
    loaded: list[RunLogSegment] = []

    def _count(row: RunLogSegment, _ctx: object) -> None:
        loaded.append(row)

    event.listen(RunLogSegment, "load", _count)
    try:
        end = console.flush_segment(run.id)
    finally:
        event.remove(RunLogSegment, "load", _count)

    assert end == 2 * len(FIRST) + len(SECOND)
    assert [r.seq for r in loaded] == [3]


def test_a_failed_segment_fetch_raises_instead_of_ending_the_read(
    db: Session, run: Run, bucket: Bucket
) -> None:
    console.append(run.id, FIRST)
    console.flush_segment(run.id)
    console.append(run.id, SECOND)
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()
    second = hashlib.sha256(SECOND.encode()).hexdigest()
    evict_local([second])
    bucket_client.install(FailingBucket(bucket, "head_blob", digests=[second]))

    # A bucket outage on the second segment is not the end of the log.
    with pytest.raises(OSError, match="bucket down"):
        console.read(run.id, 0, 10_000)


def test_a_recreation_before_the_first_cut_is_not_cut_at_offset_0(
    db: Session, run: Run, bucket: Bucket
) -> None:
    run.log_state = RunLogState.LIVE
    db.commit()
    console.append(run.id, "first\n", offset=0, cursor=6)
    console.local_path(run.id).unlink()
    console.append(run.id, "second\n", offset=6, cursor=13)

    console.flush_segment(run.id)

    assert _segments(db, run) == []


def test_a_regrowth_during_a_cut_drops_the_cut(
    db: Session, run: Run, bucket: Bucket, at_checkpoint: Any
) -> None:
    run.log_state = RunLogState.LIVE
    db.commit()
    console.append(run.id, "first\n")
    console.flush_segment(run.id)
    # A file past the last segment, so the cut gets to its copy.
    console.local_path(run.id).write_text("zzzzzzzzzz")

    def regrow() -> None:
        # The monitor recreates the log between the marker check and the insert.
        console.local_path(run.id).unlink()
        console.append(run.id, "second\nthird\n", offset=6)

    at_checkpoint("runs.console.segment.copied", regrow)

    console.flush_segment(run.id)

    assert _segments(db, run) == [(1, 0, 6)]
