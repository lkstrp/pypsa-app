"""The `callback` job: the in-loop runner that delivers one run-settle webhook."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs.callback_delivery import deliver_callback

if TYPE_CHECKING:
    from pypsa_app.backend.jobs.inloop import InLoopRunner, JobRef, JobSignals
    from pypsa_app.worker.jobs import Runtime


async def run_callback(job: JobRef, signals: JobSignals) -> None:
    """Run a claimed ``callback`` job in the loop."""
    del signals
    await deliver_callback(job)


def entry(runtime: Runtime) -> InLoopRunner:
    """Return the `callback` runner, which needs nothing from the host."""
    del runtime
    return run_callback
