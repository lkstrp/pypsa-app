"""The job runtime, and the rule for where background work goes.

Background work takes one of four mechanisms.

Durable queue, a ``jobs`` row inserted in the business transaction. Child kinds run
as worker subprocesses, in-loop kinds as worker tasks through ``inloop.drive``, and
lease, snooze and attempts are written only in ``queue``. Use it for any work that
must survive a crash or a restart.

Each kind counts under one capacity, the lanes a worker claims and caps. ``run``,
``task`` and ``turn`` carry runs, long children such as clones and settles, and
assistant turns. ``io`` is the lane for short outbound I/O, so a stop, callback or
email never waits behind long ``task`` children. It carries ``stop`` and the in-loop
``callback`` kinds, and the ``email`` kind will follow.

Nudge (``nudge``), a wakeup hint published on commit. The poll holds the truth, so a
lost nudge costs one claim interval.

Worker tick and paced phases (``pypsa_app.worker.tick``), periodic sweeps for work
that is idempotent and safe to skip once.

Structural concurrency, the server loops, heartbeats (``liveness``), listeners and
pumps that live as long as their owner, and ``gather``, ``TaskGroup`` or
``to_thread`` inside one request or job.

``tests/structure/test_background_allowlist.py`` counts every raw ``create_task``,
``BackgroundTasks``, ``Thread``, ``ThreadPoolExecutor`` or ``run_in_executor`` site.
A new site needs a deliberate entry there, and work a crash would lose belongs on the
queue instead.

The package re-exports nothing, since ``database`` imports ``nudge`` and ``queue``
imports ``database``.
"""
