"""A committed settle is delivered by a fresh worker even when no job ever ran."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

from pypsa_app.backend.models import CallbackOutbox, Run, RunStatus
from pypsa_app.backend.services.runs import callback_delivery
from pypsa_app.backend.services.runs.status import transition
from pypsa_app.worker.jobs.callback import run_callback
from tests.support.agent_monitors import add_run
from tests.support.callbacks import open_callback_jobs, outbox_for
from tests.support.users import add_project, add_user
from tests.support.waiting import async_wait_for
from tests.worker.loop.helpers import FakeSpawner, _running, _worker

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_HOOK = "http://listener.invalid/hook"


@pytest.fixture(autouse=True)
def _reset_transport():
    yield
    callback_delivery.transport.reset()


async def test_a_settle_committed_before_a_crash_is_posted_once_by_a_fresh_worker(
    engine_db: Session,
) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    run = add_run(engine_db, project=project, status=RunStatus.RUNNING, exit_code=None)
    run.callback_url = _HOOK
    engine_db.commit()
    run_id = run.id
    # The settle commits and the process dies before any job ran.
    assert transition(engine_db, run_id, RunStatus.COMPLETED) is not None
    engine_db.commit()
    (row,) = outbox_for(engine_db, run_id)
    row_id = row.id
    assert len(open_callback_jobs(engine_db, run_id)) == 1

    requests: list[httpx.Request] = []

    def _ok(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    callback_delivery.transport.install(httpx.MockTransport(_ok))
    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({"io"}),
        caps={"io": 1},
        runners={"callback": run_callback},
    )

    def _sent() -> bool | None:
        engine_db.expire_all()
        return engine_db.get(CallbackOutbox, row_id).sent_at is not None or None

    async with _running(worker):
        await async_wait_for(
            _sent, timeout=5.0, interval=0.02, message="the callback was delivered"
        )

    assert [str(r.url) for r in requests] == [_HOOK]
    assert requests[0].headers["webhook-id"] == str(row_id)
    engine_db.expire_all()
    assert engine_db.get(Run, run_id).status is RunStatus.COMPLETED
    assert open_callback_jobs(engine_db, run_id) == []
