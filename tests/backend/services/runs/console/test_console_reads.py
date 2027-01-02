"""The console package's tiered reads: the local file, then the archived blob."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.runs import console
from pypsa_app.backend.workdir.paths import local_store

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket
    from pypsa_app.backend.models import Run

BLOB = b"".join(f"line {i:02d}\n".encode() for i in range(20))


def _archived(make_run: Callable[..., Run], bucket: Bucket) -> Run:
    digest = hashlib.sha256(BLOB).hexdigest()
    bucket.put_bytes(f"objects/{digest}", BLOB)
    return make_run(log_hash=digest)


def test_a_read_before_settle_comes_from_the_local_file(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    console.append(run.id, "0123456789")

    assert console.read(run.id, 2, 3) == b"234"
    assert console.tail(run.id, 100) == "0123456789"
    assert console.read(make_run().id, 0, 100) == b""


def test_a_read_with_the_local_file_gone_streams_the_blob(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = _archived(make_run, bucket)

    assert console.read(run.id, 5, 6) == BLOB[5:11]
    assert console.tail(run.id, 20) == "line 18\nline 19\n"
    assert [line.text for line in console.lines(run.id, tail=2)] == [
        "line 18",
        "line 19",
    ]
    assert not console.local_path(run.id).parent.exists()


def test_a_local_file_wins_over_the_blob(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = _archived(make_run, bucket)
    console.append(run.id, "local\n")

    assert console.read(run.id, 0, 100) == b"local\n"


@pytest.mark.parametrize(
    "text",
    [
        "Job {}: solving",
        "Finished jobid: {} (Rule: solve)",
        "rule solve:\n    jobid: {}",
    ],
    ids=["job", "finished", "block"],
)
def test_an_endless_job_id_stays_untagged(
    db: Session, make_run: Callable[..., Run], text: str
) -> None:
    run = make_run()
    console.append(run.id, text.format("1" * 5000) + "\n")

    assert {line.job for line in console.lines(run.id, tail=10)} == {None}


def test_a_failed_cache_fetch_reads_as_empty(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(log_hash="0" * 64)  # no bucket holds it

    assert console.read(run.id, 0, 100) == b""
    assert console.tail(run.id, 100) == ""


def test_a_stream_resolves_the_blob_once(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = _archived(make_run, bucket)
    reader = console.Reader(run.id)
    got = reader.read(0, 7)

    # A stream that looked the run up again would now find no archive.
    run.log_hash = None
    db.commit()
    while chunk := reader.read(len(got), 7):
        got += chunk

    assert got == BLOB


def test_a_blob_lost_mid_stream_raises(
    db: Session,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    make_run: Callable[..., Run],
) -> None:
    run = _archived(make_run, bucket)
    reader = console.Reader(run.id)
    assert reader.read(0, 7) == BLOB[:7]
    local_store().local_path(run.log_hash).unlink()

    def down(digest: str) -> int | None:
        msg = "bucket down"
        raise OSError(msg)

    monkeypatch.setattr(bucket, "head_blob", down)

    with pytest.raises(OSError, match="bucket down"):
        reader.read(7, 7)
