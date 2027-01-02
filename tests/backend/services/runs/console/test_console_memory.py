"""Every reader of a console works in memory that does not grow with the log."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console import _reads
from tests.support.memory import peak_traced

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run

LIMIT = 32 * 1024 * 1024
MIB = 1024 * 1024
GIB = 1024 * MIB


class GeneratedConsole:
    """``head``, then ``unit`` repeated up to ``size`` bytes, never held in full."""

    def __init__(self, head: bytes, unit: bytes, size: int) -> None:
        self._head = head
        self._unit = unit
        self._size = size
        self._block = unit * (64 * 1024 // len(unit) + 2)

    def read(self, offset: int, limit: int) -> bytes:
        limit = max(0, min(limit, self._size - offset))
        head = self._head[offset : offset + limit]
        start = (offset + len(head) - len(self._head)) % len(self._unit)
        return head + self._block[start : start + limit - len(head)]


# The head, the repeated unit and the size of each console.
CONSOLES = [
    pytest.param(b"Job 1: ", b"x", 100 * MIB, id="one-100mb-line"),
    pytest.param(b"rule a:\n", b"    x\n", 2 * MIB, id="300k-indented-lines"),
    pytest.param(
        b"rule a:\n",
        b"    x\n",
        18 * MIB,
        id="3m-indented-lines",
        marks=pytest.mark.slow,
    ),
    pytest.param(
        b"",
        b"Job 1: " + b"x" * 60000 + b"\n",
        2 * GIB,
        id="2gb-console",
        marks=pytest.mark.slow,
    ),
    pytest.param(b"Job 1: ", b"x", 2 * GIB, id="one-2gb-line", marks=pytest.mark.slow),
]


@pytest.fixture
def run_of(
    db: Session, monkeypatch: pytest.MonkeyPatch, make_run: Callable[..., Run]
) -> Callable[[bytes, bytes, int], uuid.UUID]:
    def make(head: bytes, unit: bytes, size: int) -> uuid.UUID:
        source = GeneratedConsole(head, unit, size)
        monkeypatch.setattr(_reads, "Reader", lambda _run_id: source)
        return make_run(status=RunStatus.COMPLETED).id

    return make


@pytest.mark.parametrize(("head", "unit", "size"), CONSOLES)
async def test_the_sse_stream_stays_under_the_limit(
    run_of: Callable[..., uuid.UUID], head: bytes, unit: bytes, size: int
) -> None:
    run_id = run_of(head, unit, size)
    sent = 0

    with peak_traced() as peak:
        async for frame in console.console_sse(run_id):
            sent += len(frame)

    assert sent > size // 2
    assert peak.bytes < LIMIT


@pytest.mark.parametrize(("head", "unit", "size"), CONSOLES)
async def test_a_json_page_stays_under_the_limit(
    run_of: Callable[..., uuid.UUID], head: bytes, unit: bytes, size: int
) -> None:
    run_id = run_of(head, unit, size)

    with peak_traced() as peak:
        body = await console.console_json_bytes(run_id, before=None, limit=5000)

    assert body != b"[]"
    assert peak.bytes < LIMIT


@pytest.mark.parametrize(("head", "unit", "size"), CONSOLES)
def test_the_job_log_stays_under_the_limit(
    run_of: Callable[..., uuid.UUID], head: bytes, unit: bytes, size: int
) -> None:
    run_id = run_of(head, unit, size)

    with peak_traced() as peak:
        text = console.job_log(run_id, 1, tail=200)

    assert len(text.encode()) <= 64 * 1024
    assert peak.bytes < LIMIT
