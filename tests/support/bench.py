"""A tiny benchmark harness: `measure` times a callable, `check_budget` gates it.

Timings accumulate in `TIMINGS` for the session so the benchmarks' conftest can
print a table and write `results.json`, whether or not a case passed.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import platform
import resource
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.benchmarks import budgets

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "TIMINGS",
    "Timing",
    "check_budget",
    "measure",
    "peak_rss_mb",
    "run_spawned",
    "single_timing",
    "write_results",
]

# Percentile grid: n=20 cuts give p5..p95, so the last cut is p95.
_P95_SAMPLES = 20


@dataclass(frozen=True)
class Timing:
    """Seconds over `n` timed calls of one case; `peak_rss_mb` when measured.

    `parts` are the seconds of the case's named steps, when it times them.
    """

    case: str
    n: int
    p50: float
    p95: float
    min: float
    max: float
    peak_rss_mb: float | None = None
    parts: dict[str, float] | None = None


TIMINGS: list[Timing] = []


def peak_rss_mb() -> float:
    """The peak RSS in MB of this process or of a child it waited for.

    Linux carries the own `ru_maxrss` over from the spawning parent, so read `VmHWM`
    there. `ru_maxrss` is bytes on macOS, KiB elsewhere.
    """
    children = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    if sys.platform == "darwin":
        own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return max(own, children) / (1024 * 1024)
    status = Path("/proc/self/status").read_text()
    own = int(status.split("VmHWM:")[1].split()[0])
    return max(own, children) / 1024


def run_spawned(name: str, target: Callable[..., None], *args: object) -> Any:
    """Run `target(*args, conn)` in a fresh spawned child and return what it sends.

    Fails the test when the child dies before it sends.
    """
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=target, args=(*args, child))
    proc.start()
    child.close()
    try:
        message = parent.recv()
    except EOFError:
        proc.join()
        pytest.fail(f"{name} child died with exit code {proc.exitcode}", pytrace=False)
    proc.join()
    return message


def single_timing(
    case: str, seconds: float, peak_mb: float, parts: dict[str, float] | None = None
) -> Timing:
    """The `Timing` of a case run once."""
    return Timing(
        case=case,
        n=1,
        p50=seconds,
        p95=seconds,
        min=seconds,
        max=seconds,
        peak_rss_mb=peak_mb,
        parts=parts,
    )


def measure(
    case: str,
    fn: Callable[[], object],
    *,
    setup: Callable[[], None] | None = None,
    warmup: int = 1,
    repeat: int,
) -> Timing:
    """Time `fn` `repeat` times after `warmup` untimed calls.

    `setup` runs before every call, warmup included, and stays outside the
    timing. With fewer than 20 samples the p95 is the max.
    """
    if repeat < 1:
        msg = "repeat must be at least 1"
        raise ValueError(msg)
    samples: list[float] = []
    for i in range(warmup + repeat):
        if setup is not None:
            setup()
        started = time.perf_counter()
        fn()
        elapsed = time.perf_counter() - started
        if i >= warmup:
            samples.append(elapsed)
    if len(samples) >= _P95_SAMPLES:
        p95 = statistics.quantiles(samples, n=20, method="inclusive")[-1]
    else:
        p95 = max(samples)
    return Timing(
        case=case,
        n=len(samples),
        p50=statistics.median(samples),
        p95=p95,
        min=min(samples),
        max=max(samples),
    )


def check_budget(timing: Timing) -> None:
    """Record `timing`, then fail when its p95 is over the case's budget.

    A case with no entry in `budgets.BUDGETS` is recorded and never fails.
    """
    TIMINGS.append(timing)
    budget = budgets.BUDGETS.get(timing.case)
    if budget is not None and timing.p95 > budget:
        pytest.fail(
            f"{timing.case}: p95 {timing.p95:.3f}s over budget {budget:.3f}s",
            pytrace=False,
        )


def write_results(path: Path) -> None:
    """Merge the session's timings into `path`, with the environment they ran in.

    `make bench` runs each module in its own session, so a case this session
    measured replaces its earlier entry and every other entry is kept.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    measured = {t.case for t in TIMINGS}
    kept = []
    if path.exists():
        kept = [
            t
            for t in json.loads(path.read_text())["timings"]
            if t["case"] not in measured
        ]
    payload = {
        "timings": kept + [asdict(t) for t in TIMINGS],
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "pypsa": version("pypsa"),
        "datarecord": version("datarecord"),
    }
    path.write_text(json.dumps(payload, indent=2))
