"""The body of a claimed ``run`` job, local or HPC alike.

``execute_run`` loads the run row, resolves its ``ComputeBackend`` and drives the run
through ``prepare``, ``launch``, ``monitor`` and ``finalize``
(``services/runs/compute/``). ``launch`` and ``monitor`` only observe, the ending is
computed once as an ``_Outcome`` and ``finalize`` settles the outputs before it
writes the terminal status through the guarded ``transition``, so the run reads RUNNING
while they settle. The reconcile sweep, the cancel service and ``delete_run`` are the
only other terminal writers.

A cancel request is the ``cancel_requested`` flag on the run's open job row, read on
every monitor tick and during the busy poll, and a row settled by anyone else also stops
the job. ``WorkerStopping`` leaves the job live and the row untouched for the adopting
worker, which resumes at ``monitor`` from the app-side console offset. A stop the
backend never confirms is handed to a ``stop`` job, which keeps cancelling and metering
the job after the row settles, and a final usage sample a confirmed stop fails to take
is handed to a ``meter`` job, which retries it.
"""

from __future__ import annotations

from pypsa_app.worker.jobs._runspec import RunSpec
from pypsa_app.worker.jobs._stopping import (
    WorkerStopping,
    deliver_stop,
    request_stop,
    stop_deferred,
)
from pypsa_app.worker.jobs.run._launch import LAUNCH_ATTEMPTS, launch
from pypsa_app.worker.jobs.run._monitor import TAIL_LIMIT
from pypsa_app.worker.jobs.run._outcome import PreparationError, WorkflowFailedError
from pypsa_app.worker.jobs.run._supervise import entry, execute_run

__all__ = [
    "LAUNCH_ATTEMPTS",
    "TAIL_LIMIT",
    "PreparationError",
    "RunSpec",
    "WorkerStopping",
    "WorkflowFailedError",
    "deliver_stop",
    "entry",
    "execute_run",
    "launch",
    "request_stop",
    "stop_deferred",
]
