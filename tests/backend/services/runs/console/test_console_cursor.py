"""The console cursor across a crash between bytes and marker, and a late append."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import Project, Run, RunLogState, RunStatus
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.runs import console
from runner import TailResponse

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

WINDOW = timedelta(hours=24)


def _run(db: Session) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
    db.add(project)
    db.flush()
    now = utcnow()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="x",
        status=RunStatus.COMPLETED,
        started_at=now,
        completed_at=now,
    )
    db.add(run)
    db.commit()
    return run


class RawTail:
    """Serve raw backend bytes, decoding with replacement like the runner."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __call__(self, offset: int, limit: int) -> TailResponse:
        piece = self.data[offset : offset + limit]
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + len(piece),
            data=piece.decode(errors="replace"),
            exited=True,
        )


def _crash_on_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.replace

    def replace(self: Path, target: Path) -> Path:
        if self.name == "stdout.tmp":
            raise KeyboardInterrupt  # the process dies between bytes and marker
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)


async def test_a_late_monitor_append_shadows_the_archived_log(
    db: Session, bucket: Bucket
) -> None:
    run = _run(db)
    await console.archive(run.id, RawTail(b"one\ntwo\n"), window=WINDOW)
    db.expire_all()
    assert db.get(Run, run.id).log_state is RunLogState.ARCHIVED
    # The run monitor's drain, in flight when the archive committed, lands now.
    console.append(run.id, "two\n", cursor=8, complete=True)
    assert console.read(run.id, 0, 100) == b"one\ntwo\n"


async def test_crash_between_bytes_and_marker_duplicates_no_chunk(
    db: Session, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db)
    console.append(run.id, "one\n", cursor=4)
    with monkeypatch.context() as m:
        _crash_on_marker(m)
        with pytest.raises(KeyboardInterrupt):
            console.append(run.id, "two\n", cursor=8)
    await console.archive(run.id, RawTail(b"one\ntwo\n"), window=WINDOW)
    db.expire_all()
    got = db.get(Run, run.id)
    assert got.log_state is RunLogState.ARCHIVED
    assert console.read(run.id, 0, 100) == b"one\ntwo\n"


async def test_crash_on_first_write_skips_no_output(
    db: Session, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db)
    raw = b"\xff\nBC\n"
    # A crash after the first bytes, before their marker: 2 backend bytes, 4 local.
    real = Path.replace

    def crash_after_bytes(self: Path, target: Path) -> Path:
        if self.name == "stdout.tmp" and self.read_text() != "0 0":
            raise KeyboardInterrupt
        return real(self, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "replace", crash_after_bytes)
        with pytest.raises(KeyboardInterrupt):
            console.append(run.id, raw[:2].decode(errors="replace"), cursor=2)
    await console.archive(run.id, RawTail(raw), window=WINDOW)
    db.expire_all()
    got = db.get(Run, run.id)
    assert got.log_state is RunLogState.ARCHIVED
    assert console.read(run.id, 0, 100) == b"\xef\xbf\xbd\nBC\n"
