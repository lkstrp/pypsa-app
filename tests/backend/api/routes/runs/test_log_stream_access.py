"""An open run log stream ends once its caller loses access."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi import Request
from sqlalchemy import select, update

from pypsa_app.backend.api.cookies import session_cookie_name
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.deps.streams import stream_gate
from pypsa_app.backend.database import db_now
from pypsa_app.backend.models import Run, RunStatus, SignIn
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console._stream import _AccessEndedError
from tests.backend.api.routes.runs.helpers import add_run
from tests.support.access_loss import LOSSES, lose_access, signed_in_member
from tests.support.gate_clock import GateClock, within
from tests.support.settings import settings_override
from tests.support.streaming_asgi import StreamingASGITransport
from tests.support.users import add_project, admin_user

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

_FORMATS = pytest.mark.parametrize("query", ["", "?format=text"], ids=["sse", "text"])


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, app: FastAPI) -> None:
    settings_override(app={"data_dir": str(tmp_path)})


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> GateClock:
    return GateClock(monkeypatch)


async def _until(body: AsyncIterator[bytes], needle: bytes) -> None:
    async def _read() -> None:
        seen = b""
        async for chunk in body:
            seen += chunk
            if needle in seen:
                return
        msg = f"stream ended before {needle!r}: {seen!r}"
        raise AssertionError(msg)

    await within(_read())


async def _read_into(chunks: list[bytes], body: AsyncIterator[bytes]) -> None:
    async for chunk in body:
        chunks.append(chunk)  # noqa: PERF401


async def _rest(body: AsyncIterator[bytes]) -> bytes:
    chunks: list[bytes] = []
    await within(_read_into(chunks, body))
    return b"".join(chunks)


def _client(app: FastAPI, **kwargs: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=StreamingASGITransport(app), base_url="http://t", **kwargs
    )


async def _lines_pass_checks(
    body: AsyncIterator[bytes], run_id: uuid.UUID, clock: GateClock
) -> None:
    """Deliver three lines, each behind a check of its own."""
    for n in range(3):
        clock.pass_recheck()
        console.append(run_id, f"after {n}\n")
        await _until(body, f"after {n}".encode())


def _complete(db: Session, run_id: uuid.UUID) -> None:
    db.get_one(Run, run_id).status = RunStatus.COMPLETED
    db.commit()


@_FORMATS
@pytest.mark.parametrize("how", LOSSES)
async def test_the_log_stream_ends_when_access_is_gone(
    app: FastAPI, db: Session, clock: GateClock, how: str, query: str
) -> None:
    app.dependency_overrides.pop(get_current_user_optional)
    member = signed_in_member(db)
    run = add_run(db, member.project, status=RunStatus.RUNNING)
    console.append(run.id, "before\n")

    async with (
        _client(app, cookies=member.cookies) as client,
        client.stream("GET", f"/runs/{run.id}/logs{query}") as response,
    ):
        assert response.status_code == 200
        body = response.aiter_bytes()
        await _until(body, b"before")

        lose_access(how, member.project.id, member.user.id, member.secret)
        clock.pass_recheck()
        console.append(run.id, "after\n")
        rest: list[bytes] = []
        # Plain text has no end marker, so only an abort shows that it is cut.
        with pytest.raises(_AccessEndedError) if query else nullcontext():
            await within(_read_into(rest, body))

    assert b"after" not in b"".join(rest)
    assert b"event: done" not in b"".join(rest)


@_FORMATS
async def test_the_log_stream_of_a_member_outlives_several_checks(
    app: FastAPI, db: Session, clock: GateClock, query: str
) -> None:
    app.dependency_overrides.pop(get_current_user_optional)
    member = signed_in_member(db)
    run = add_run(db, member.project, status=RunStatus.RUNNING)
    console.append(run.id, "before\n")

    async with (
        _client(app, cookies=member.cookies) as client,
        client.stream("GET", f"/runs/{run.id}/logs{query}") as response,
    ):
        body = response.aiter_bytes()
        await _until(body, b"before")
        await _lines_pass_checks(body, run.id, clock)
        _complete(db, run.id)
        await _rest(body)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}], ids=["local"])
async def test_the_log_stream_keeps_running_with_auth_off(
    app: FastAPI, db: Session, clock: GateClock
) -> None:
    run = add_run(db, add_project(db, admin_user(db)), status=RunStatus.RUNNING)
    console.append(run.id, "before\n")

    async with (
        _client(app) as client,
        client.stream("GET", f"/runs/{run.id}/logs") as response,
    ):
        body = response.aiter_bytes()
        await _until(body, b"before")
        await _lines_pass_checks(body, run.id, clock)
        _complete(db, run.id)
        assert b"event: done" in await _rest(body)


async def test_a_check_does_not_count_as_use_of_the_sign_in(
    db: Session, clock: GateClock
) -> None:
    member = signed_in_member(db)
    # Past half of the idle limit, where a request would stamp the use.
    db.execute(update(SignIn).values(last_used_at=db_now(-timedelta(days=4))))
    db.commit()
    before = db.scalars(select(SignIn.last_used_at)).one()
    cookie = f"{session_cookie_name()}={member.secret}"
    request = Request({"type": "http", "headers": [(b"cookie", cookie.encode())]})

    gate = stream_gate(request, member.user.id, member.project.id)
    clock.pass_recheck()

    assert await gate.allows()
    db.expire_all()
    assert db.scalars(select(SignIn.last_used_at)).one() == before
