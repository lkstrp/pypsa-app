"""The `callback` runner against a real outbox row and job, over a mock transport."""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.liveness import current_instance_id
from pypsa_app.backend.models import CallbackOutbox, Job
from pypsa_app.backend.services.runs import callback_delivery
from pypsa_app.backend.services.runs.callback_delivery import deliver_callback

URL = "https://hooks.example.com/tok-s3cr3t/path?key=qv4lue"
PAYLOAD = {
    "type": "run.settled",
    "timestamp": "2026-12-16T10:00:00+00:00",
    "data": {"run_id": "r1", "status": "COMPLETED"},
}


@dataclass
class Seen:
    requests: list[httpx.Request]


def _serve(handler) -> Seen:
    seen = Seen([])

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.requests.append(request)
        return handler(request)

    callback_delivery.transport.install(httpx.MockTransport(wrapped))
    return seen


@pytest.fixture(autouse=True)
def _reset_transport():
    yield
    callback_delivery.transport.reset()
    callback_delivery.deadline.reset()


def _setup(db: Session, *, attempts: int = 0, **values: object) -> Job:
    row = CallbackOutbox(
        run_id=uuid.uuid4(), url=URL, payload=PAYLOAD, attempts=attempts, **values
    )
    db.add(row)
    db.flush()
    queue.enqueue(db, "callback", row.id, group_key=None)
    db.commit()
    job = queue.claim_job(db, kinds=("callback",), claimed_by=current_instance_id())
    assert job is not None
    return job


def _row(db: Session, job: Job) -> CallbackOutbox:
    db.expire_all()
    row = db.get(CallbackOutbox, job.ref_id)
    assert row is not None
    return row


def _job(db: Session, job: Job) -> Job:
    db.expire_all()
    row = db.get(Job, job.id)
    assert row is not None
    return row


def _in(db: Session, when) -> float:
    return (when - db.scalar(db_now())).total_seconds()


async def test_request_carries_headers_and_envelope(engine_db: Session) -> None:
    seen = _serve(lambda _r: httpx.Response(200))
    job = _setup(engine_db)

    await deliver_callback(job)

    (request,) = seen.requests
    assert str(request.url) == URL
    assert request.headers["webhook-id"] == str(job.ref_id)
    assert request.headers["webhook-timestamp"].isdigit()
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == PAYLOAD


async def test_2xx_stamps_sent_and_closes_the_job(engine_db: Session) -> None:
    _serve(lambda _r: httpx.Response(204))
    job = _setup(engine_db)

    await deliver_callback(job)

    row = _row(engine_db, job)
    assert (row.attempts, row.last_status, row.last_error) == (1, 204, None)
    assert row.sent_at is not None
    assert row.failed_at is None
    assert _job(engine_db, job).done_at is not None


async def test_410_is_final(engine_db: Session) -> None:
    _serve(lambda _r: httpx.Response(410))
    job = _setup(engine_db)

    await deliver_callback(job)

    row = _row(engine_db, job)
    assert row.failed_at is not None
    assert row.sent_at is None
    assert row.last_status == 410
    assert _job(engine_db, job).done_at is not None


async def test_307_is_not_followed_and_fails_the_attempt(engine_db: Session) -> None:
    seen = _serve(lambda _r: httpx.Response(307, headers={"location": "http://x/y"}))
    job = _setup(engine_db)

    await deliver_callback(job)

    assert len(seen.requests) == 1
    assert _row(engine_db, job).last_status == 307
    assert _job(engine_db, job).done_at is None


@pytest.mark.parametrize("status", [404, 500])
async def test_other_statuses_retry_by_the_backoff(
    engine_db: Session, status: int
) -> None:
    _serve(lambda _r: httpx.Response(status))
    job = _setup(engine_db)

    await deliver_callback(job)

    row = _row(engine_db, job)
    assert (row.last_status, row.last_error, row.sent_at, row.failed_at) == (
        status,
        f"HTTP {status}",
        None,
        None,
    )
    held = _job(engine_db, job)
    assert (held.done_at, held.claimed_by) == (None, None)
    assert 25 < _in(engine_db, held.run_after) <= 34


async def test_429_honours_retry_after(engine_db: Session) -> None:
    _serve(lambda _r: httpx.Response(429, headers={"retry-after": "120"}))
    job = _setup(engine_db)

    await deliver_callback(job)

    assert 115 < _in(engine_db, _job(engine_db, job).run_after) <= 121


async def test_503_retry_after_is_clamped_to_five_hours(engine_db: Session) -> None:
    _serve(lambda _r: httpx.Response(503, headers={"retry-after": "99999"}))
    job = _setup(engine_db)

    await deliver_callback(job)

    wait = _in(engine_db, _job(engine_db, job).run_after)
    assert 5 * 3600 - 10 < wait <= 5 * 3600


async def test_an_oversized_retry_after_is_clamped_to_five_hours(
    engine_db: Session,
) -> None:
    _serve(lambda _r: httpx.Response(503, headers={"retry-after": "9" * 20}))
    job = _setup(engine_db)

    await deliver_callback(job)

    wait = _in(engine_db, _job(engine_db, job).run_after)
    assert 5 * 3600 - 10 < wait <= 5 * 3600


async def test_unparseable_retry_after_falls_back_to_the_backoff(
    engine_db: Session,
) -> None:
    _serve(lambda _r: httpx.Response(503, headers={"retry-after": "soon"}))
    job = _setup(engine_db)

    await deliver_callback(job)

    assert 25 < _in(engine_db, _job(engine_db, job).run_after) <= 34


@pytest.mark.parametrize("value", ["0", "Wed, 21 Oct 2015 07:28:00 GMT"])
async def test_a_zero_or_past_retry_after_waits_the_backoff_base(
    engine_db: Session, value: str
) -> None:
    _serve(lambda _r: httpx.Response(503, headers={"retry-after": value}))
    job = _setup(engine_db)

    await deliver_callback(job)

    assert 29 < _in(engine_db, _job(engine_db, job).run_after) <= 31


async def test_retry_after_http_date(engine_db: Session) -> None:
    _serve(
        lambda _r: httpx.Response(
            503, headers={"retry-after": "Wed, 21 Oct 2099 07:28:00 GMT"}
        )
    )
    job = _setup(engine_db)

    await deliver_callback(job)

    assert _in(engine_db, _job(engine_db, job).run_after) > 4.9 * 3600


async def test_timeout_leaves_no_status_and_no_url_in_the_error(
    engine_db: Session,
) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        msg = f"timed out talking to {request.url}"
        raise httpx.ConnectTimeout(msg)

    _serve(boom)
    job = _setup(engine_db)

    await deliver_callback(job)

    row = _row(engine_db, job)
    assert row.last_status is None
    assert row.last_error is not None
    assert row.last_error.startswith("ConnectTimeout")
    for secret in ("tok-s3cr3t", "qv4lue", "/path"):
        assert secret not in row.last_error
    assert _job(engine_db, job).done_at is None


async def test_a_stalled_receiver_is_cut_off_at_the_deadline(
    engine_db: Session,
) -> None:
    async def stall(_request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        return httpx.Response(200)

    callback_delivery.deadline.install(0.1)
    _serve(stall)
    job = _setup(engine_db)

    await asyncio.wait_for(deliver_callback(job), timeout=10)

    row = _row(engine_db, job)
    assert row.last_status is None
    assert row.last_error is not None
    assert row.last_error.startswith("TimeoutError")
    assert _job(engine_db, job).done_at is None


async def test_the_thirteenth_failed_post_gives_up(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    _serve(lambda _r: httpx.Response(500))
    job = _setup(engine_db, attempts=queue.CALLBACK_RETRIES)

    with caplog.at_level(logging.WARNING):
        await deliver_callback(job)

    row = _row(engine_db, job)
    assert row.attempts == queue.CALLBACK_RETRIES + 1
    assert row.failed_at is not None
    assert row.last_status == 500
    assert _job(engine_db, job).done_at is not None
    assert caplog.records
    assert "tok-s3cr3t" not in caplog.text
    assert "qv4lue" not in caplog.text


async def test_the_twelfth_failed_post_still_retries(engine_db: Session) -> None:
    _serve(lambda _r: httpx.Response(500))
    job = _setup(engine_db, attempts=queue.CALLBACK_RETRIES - 1)

    await deliver_callback(job)

    assert _row(engine_db, job).failed_at is None
    assert _job(engine_db, job).done_at is None


async def test_a_sent_row_closes_the_job_without_a_post(engine_db: Session) -> None:
    seen = _serve(lambda _r: httpx.Response(200))
    job = _setup(engine_db, sent_at=db_now(-timedelta(minutes=1)))

    await deliver_callback(job)

    assert seen.requests == []
    assert _job(engine_db, job).done_at is not None
