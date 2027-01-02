"""Every figure of the network page, rendered once in a fresh spawned child.

The child's record cache is cold and its peak memory is this case's own. The
catalogue is built first and untimed, then the record cache is cleared.
"""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.charts.bound import Bound
from pypsa_app.backend.services.charts.profile import network_catalogue
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.workdir.record import record_version
from recordstats import clear_record_cache, engine
from tests.support.bench import (
    check_budget,
    peak_rss_mb,
    run_spawned,
    single_timing,
)

if TYPE_CHECKING:
    from multiprocessing.connection import Connection
    from pathlib import Path

pytestmark = pytest.mark.benchmark

# The statistics queries the page's figures issue, changed only by a recipe.
PAGE_QUERIES = 22


def _page_child(record: Path, conn: Connection) -> None:
    """Render the page, then send `(seconds, peak_mb, [(query id, seconds)])`."""
    # pypsa is imported lazily by the first query, and is not query work.
    import pypsa.statistics  # noqa: F401

    catalogue = network_catalogue(record, "net")
    bound = Bound("records", ("net",), record_version(record), {"net": record})
    clear_record_cache()

    queries: list[tuple[str, float]] = []
    started: list[float] = []
    figure, issued = "", 0

    def start(*_: object) -> None:
        started.append(time.perf_counter())

    def stop(*_: object) -> None:
        nonlocal issued
        issued += 1
        seconds = time.perf_counter() - started.pop()
        queries.append((f"{figure}#{issued}", seconds))

    # Watches the one function every query passes, without replacing it.
    monitoring = sys.monitoring
    tool, events = monitoring.PROFILER_ID, monitoring.events
    code = engine._compute_record.__code__
    monitoring.use_tool_id(tool, "network-page")
    monitoring.register_callback(tool, events.PY_START, start)
    monitoring.register_callback(tool, events.PY_RETURN, stop)
    monitoring.set_local_events(tool, code, events.PY_START | events.PY_RETURN)

    began = time.perf_counter()
    for entry in catalogue.entries:
        if entry.definition is not None:
            figure, issued = entry.slug, 0
            render_definition(entry.definition, bound)
    elapsed = time.perf_counter() - began
    conn.send((elapsed, peak_rss_mb(), queries))
    conn.close()


def test_network_page(page_record_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # No map tiles: the child must not depend on the network.
    monkeypatch.setenv("PYPSA_APP_APP_OSM_TILES_URL", "none")
    elapsed, peak, queries = run_spawned("page", _page_child, page_record_path)

    assert len(queries) == PAGE_QUERIES, [query for query, _ in queries]
    parts = {query: round(seconds, 3) for query, seconds in queries}
    check_budget(single_timing("page.network.year", elapsed, peak, parts))
