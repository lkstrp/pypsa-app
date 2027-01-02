"""The console cursor across a crash between bytes and marker, and a late append."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import Run, RunLogState
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console import _files
from runner import TailResponse
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

WINDOW = timedelta(hours=24)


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
            filled=len(piece) >= limit,
        )


def _crash_on_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.replace

    def replace(self: Path, target: Path) -> Path:
        if self.name == "stdout.tmp":
            raise KeyboardInterrupt  # the process dies between bytes and marker
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)


async def test_a_late_monitor_append_shadows_the_archived_log(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    run = make_run()
    await console.archive(run.id, RawTail(b"one\ntwo\n"), window=WINDOW)
    db.expire_all()
    assert db.get(Run, run.id).log_state is RunLogState.ARCHIVED
    # The run monitor's drain, in flight when the archive committed, lands now.
    console.append(run.id, "two\n", cursor=8, complete=True)
    assert console.read(run.id, 0, 100) == b"one\ntwo\n"


async def test_crash_between_bytes_and_marker_duplicates_no_chunk(
    db: Session,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    make_run: Callable[..., Run],
) -> None:
    run = make_run()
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
    db: Session,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    make_run: Callable[..., Run],
) -> None:
    run = make_run()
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


NOTICE = (
    b"[pypsa-app] Console output stops here: the run reached the limit of 4096"
    b" bytes. Later output is not kept.\n"
)


def _local(run: Run) -> bytes:
    return console.local_path(run.id).read_bytes()


def test_an_append_across_the_limit_writes_what_fits_and_one_notice(
    make_run: Callable[..., Run],
) -> None:
    settings_override(runs={"log_max_bytes": 4096})
    run = make_run()
    console.append(run.id, "a" * 4000, cursor=4000)
    assert not console.capped(run.id)

    size = console.append(run.id, "b" * 200, cursor=4200, complete=True)

    kept = b"a" * 4000 + b"b" * 96 + b"\n" + NOTICE
    assert (console.capped(run.id), size, _local(run)) == (True, len(kept), kept)
    # The cursor covers the notice, so a segment cut can carry it.
    assert _files.cursor(run.id) == (4200, len(kept))
    assert not _files.is_complete(run.id)

    assert console.append(run.id, "more\n", cursor=4205, complete=True) == len(kept)
    assert _local(run) == kept
    assert _files.cursor(run.id) == (4200, len(kept))
    assert not _files.is_complete(run.id)


@pytest.mark.parametrize(
    ("head", "text", "kept"),
    [
        pytest.param("", "x" * 4095 + "é y", "x" * 4095 + "\n", id="inside-a-char"),
        pytest.param("", "x" * 4094 + "é y", "x" * 4094 + "é\n", id="after-a-char"),
        pytest.param("", "x" * 4095 + "\nmore", "x" * 4095 + "\n", id="after-a-line"),
        pytest.param("x" * 4096, "more", "x" * 4096 + "\n", id="full-mid-line"),
    ],
)
def test_the_cut_keeps_characters_whole_and_the_notice_on_its_own_line(
    make_run: Callable[..., Run], head: str, text: str, kept: str
) -> None:
    settings_override(runs={"log_max_bytes": 4096})
    run = make_run()
    console.append(run.id, head)

    console.append(run.id, text)

    assert _local(run) == kept.encode() + NOTICE


async def test_output_ending_exactly_at_the_limit_is_complete(
    db: Session, bucket: Bucket, make_run: Callable[..., Run]
) -> None:
    settings_override(runs={"log_max_bytes": 4096})
    run = make_run()

    await console.archive(run.id, RawTail(b"x" * 4096), window=WINDOW)

    db.expire_all()
    assert db.get(Run, run.id).log_state is RunLogState.ARCHIVED
    assert console.read(run.id, 0, 10_000) == b"x" * 4096


def test_a_crash_before_the_capped_cursor_caps_again_on_resume(
    monkeypatch: pytest.MonkeyPatch, make_run: Callable[..., Run]
) -> None:
    settings_override(runs={"log_max_bytes": 4096})
    run = make_run()
    console.append(run.id, "a" * 4000, cursor=4000)
    with monkeypatch.context() as m:
        _crash_on_marker(m)
        with pytest.raises(KeyboardInterrupt):
            console.append(run.id, "b" * 200, cursor=4200)

    # The notice lies past the recorded size, so it goes with the bytes before it.
    assert console.resume(run.id) == 4000
    assert (console.capped(run.id), _local(run)) == (False, b"a" * 4000)

    console.append(run.id, "b" * 200, cursor=4200)

    kept = b"a" * 4000 + b"b" * 96 + b"\n" + NOTICE
    assert (console.capped(run.id), _local(run)) == (True, kept)
