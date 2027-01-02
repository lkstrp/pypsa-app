"""`convert_to_record` wall time and peak RSS, each run in a fresh spawned child.

The conversion runs in a child of that spawned process, so the peak is the larger
`ru_maxrss` of the two.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.workdir.conversion import convert_to_record
from tests.support.bench import (
    check_budget,
    peak_rss_mb,
    run_spawned,
    single_timing,
)
from tests.support.scale_network import build_scale_network

if TYPE_CHECKING:
    from multiprocessing.connection import Connection

    from tests.support.bench import Timing

pytestmark = pytest.mark.benchmark

NETWORK_ENV = "PYPSA_APP_BENCH_NETWORK"


def _convert_child(source: Path, work: Path, conn: Connection) -> None:
    """Convert `source`, then send `("ok", seconds, peak_mb)` or `("refused", msg)`."""
    try:
        started = time.perf_counter()
        convert_to_record(
            source,
            work / "bench.record",
            staging_root=work / "staging",
            origin="converted",
            source_path=None,
            run_id=None,
            display_name=source.name,
            replace=True,
            currency=None,
        )
        elapsed = time.perf_counter() - started
        conn.send(("ok", elapsed, peak_rss_mb()))
    except UnprocessableError as exc:
        conn.send(("refused", exc.detail))
    finally:
        conn.close()


def _run_convert(source: Path, work: Path) -> Timing:
    """Convert `source` in a spawned child and build the case's `Timing`."""
    message = run_spawned("convert", _convert_child, source, work)
    if message[0] == "refused":
        pytest.fail(f"convert refused the network: {message[1]}", pytrace=False)
    _, elapsed, peak = message
    return single_timing(f"convert.nc.{source.stem}", elapsed, peak)


def test_convert_scale(tmp_path: Path) -> None:
    source = tmp_path / "scale.nc"
    build_scale_network().export_to_netcdf(source)
    check_budget(_run_convert(source, tmp_path))


def test_convert_env_network(tmp_path: Path) -> None:
    named = os.environ.get(NETWORK_ENV)
    if not named:
        pytest.skip(f"{NETWORK_ENV} is not set")
    check_budget(_run_convert(Path(named), tmp_path))
