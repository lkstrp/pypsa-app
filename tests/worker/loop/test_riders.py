"""The worker loop's riders: settle under task, stop under io, delivery under turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pypsa_app.backend.models import (
        Job,
    )
    from pypsa_app.backend.settings import Capacity, JobKind
    from pypsa_app.worker.loop import JobSignals
from tests.support.waiting import async_wait_for
from tests.worker.loop.helpers import (
    ALL_CAPS,
    FakeRunner,
    FakeSpawner,
    _enqueue,
    _job,
    _mark_done,
    _passes,
    _running,
    _worker,
)

# -- riders, settle under task, delivery under turn ----------------------------


async def test_a_settle_job_waits_for_a_task_child_under_the_task_cap(
    engine_db,
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"task"}), caps={"task": 1})
    task_ref = _enqueue("reconcile")

    async with _running(worker):
        await async_wait_for(
            lambda: spawner.children or None,
            timeout=5.0,
            interval=0.02,
            message="the task is claimed",
        )
        settle_ref = _enqueue("settle")
        await _passes(worker)
        assert len(spawner.children) == 1
        assert _job(settle_ref, "settle").claimed_by is None

        _mark_done("reconcile", task_ref)
        spawner.children[0].finish()
        await async_wait_for(
            lambda: len(spawner.children) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="the settle is claimed",
        )
        assert spawner.children[1].kind == "settle"
        assert spawner.children[1].ref_id == settle_ref

        # A held settle fills the same cap.
        _enqueue("clone")
        await _passes(worker)
        assert len(spawner.children) == 2
        assert worker.held == {"task": 1}


async def test_a_stop_job_is_claimed_while_the_task_cap_is_full(engine_db) -> None:
    spawner = FakeSpawner()
    worker = _worker(
        spawner, kinds=frozenset({"task", "io"}), caps={"task": 1, "io": 1}
    )
    _enqueue("settle")

    async with _running(worker):
        await async_wait_for(
            lambda: spawner.children or None,
            timeout=5.0,
            interval=0.02,
            message="the settle is claimed",
        )
        stop_ref = _enqueue("stop")
        await async_wait_for(
            lambda: len(spawner.children) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="the stop is claimed",
        )
        assert spawner.children[1].kind == "stop"
        assert spawner.children[1].ref_id == stop_ref
        assert worker.held == {"task": 1, "io": 1}


@pytest.mark.parametrize(
    ("capacity", "runners", "served"),
    [
        ("run", (), {"run"}),
        (
            "task",
            (),
            {
                "settle",
                "reconcile",
                "publish",
                "proposal",
                "archive_log",
                "meter",
            },
        ),
        ("io", (), {"stop"}),
        ("io", ("email",), {"stop", "email"}),
        ("turn", (), set()),
        ("turn", ("turn",), {"turn"}),
        ("turn", ("turn", "delivery"), {"turn", "delivery"}),
    ],
    ids=lambda v: "+".join(v) or "none" if isinstance(v, tuple) else None,
)
def test_a_worker_serves_the_job_kinds_its_capacity_carries(
    capacity: Capacity, runners: tuple[JobKind, ...], served: set[JobKind]
) -> None:
    async def runner(job: Job, signals: JobSignals) -> None:
        return None

    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({capacity}),
        caps=ALL_CAPS,
        runners=dict.fromkeys(runners, runner),
    )

    assert worker.kinds == served


async def test_a_delivery_waits_for_a_running_turn_under_the_turn_cap(
    engine_db,
) -> None:
    turn_runner = FakeRunner()
    delivery_runner = FakeRunner()
    delivery_runner.release.set()
    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps={"turn": 1},
        runners={"turn": turn_runner, "delivery": delivery_runner},
    )
    _enqueue("turn")

    async with _running(worker):
        await async_wait_for(
            lambda: turn_runner.calls or None,
            timeout=5.0,
            interval=0.02,
            message="the turn is claimed",
        )
        delivery_ref = _enqueue("delivery")
        await _passes(worker, 6)
        assert delivery_runner.calls == []
        assert _job(delivery_ref, "delivery").claimed_by is None
        assert worker.held == {"turn": 1}

        turn_runner.release.set()
        await async_wait_for(
            lambda: delivery_runner.calls or None,
            timeout=5.0,
            interval=0.02,
            message="the delivery after the turn ends",
        )
        assert delivery_runner.calls[0][0].ref_id == delivery_ref
