"""Shared chart test helper: a definition in, a payload out, through the real
entry points.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.charts.bound import Bound, combine
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    ConversionStamp,
    write_network_record,
)
from recordstats import StatisticsFrame, StatisticsQuery
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import solved, timed_network

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from _pytest.mark import ParameterSet

    from pypsa_app.backend.schemas.charts import ChartPayload
    from pypsa_app.backend.services.charts.bound import Binds


def per_fixture(*names: str) -> list[ParameterSet]:
    """Statistics fixture names as params, each in the group that builds it."""
    return [pytest.param(name, id=name, marks=group_of(name)) for name in names]


def stamped_copy(record: Path, dest: Path, currency: str) -> Path:
    """A copy of `record` whose conversion stamp names `currency`."""
    shutil.copytree(record, dest)
    manifest = dest / "manifest.json"
    doc = json.loads(manifest.read_text())
    stamp = ConversionStamp(
        format=RECORD_FORMAT, name="", origin="converted", currency=currency
    )
    doc.setdefault("meta", {})["pypsa_app"] = stamp.model_dump()
    manifest.write_text(json.dumps(doc))
    return dest


def bound_over(binds: Binds, locals: Mapping[str, Path]) -> Bound:  # noqa: A002
    """A `Bound` over `locals`: paths from the keys, version empty."""
    return Bound("p", binds, tuple(locals), "", dict(locals))


def file_bound(locals: Mapping[str, Path], project_id: str = "p") -> Bound:  # noqa: A002
    """A `Bound` over files as they are now, which the cache may keep a payload of."""
    digests = [hashlib.sha256(f.read_bytes()).hexdigest() for f in locals.values()]
    version = combine(tuple(locals), digests)
    return Bound(project_id, "files", tuple(locals), version, dict(locals))


def render_payload(
    source: str,
    query: dict[str, Any],
    records: Sequence[Path],
    network_ids: Sequence[str],
    form: str | None = None,
    facet: str | None = None,
    fold: int | None = None,
    marks: Any = None,
) -> ChartPayload:
    """Validate `(source, form, query)` as a mapping and draw it over `records`."""
    raw: dict[str, Any] = {
        "source": source,
        "query": query,
        "networks": list(network_ids),
    }
    if form is not None:
        raw["form"] = form
    if facet is not None:
        raw["facet"] = facet
    if fold is not None:
        raw["fold"] = fold
    if marks is not None:
        raw["marks"] = marks
    return render_definition(
        parse_definition(raw),
        bound_over("records", dict(zip(network_ids, records, strict=True))),
    )


def synthetic(
    frame: pd.DataFrame, **query: Any
) -> tuple[StatisticsFrame, StatisticsQuery]:
    """A statistics result over `frame` and the query that would have produced it."""
    dims = tuple(c for c in frame.columns if c != "value")
    metric = query.pop("metric", "installed_capacity")
    return (
        StatisticsFrame(frame=frame, unit="MW", dimensions=dims),
        StatisticsQuery(metric=metric, networks=["n"], **query),
    )


def sankey_unit_record(
    path: Path, other_unit: str, other_carrier: str = "AC", *, with_load: bool = False
) -> Path:
    """Two buses with known dispatch and different units for Sankey tests."""
    n = timed_network()
    n.add("Bus", "a", carrier="AC", unit="MWh")
    n.add("Bus", "b", carrier=other_carrier, unit=other_unit)
    n.add("Generator", "gena", bus="a", carrier="wind")
    n.add("Generator", "genb", bus="b", carrier="wind")
    n.generators_t.p = pd.DataFrame(
        {"gena": [1.0, 1.0], "genb": [0.5, 0.5]}, index=n.snapshots
    )
    if with_load:
        n.add("Load", "load", bus="a", carrier="wind")
        n.loads_t.p = pd.DataFrame({"load": [0.5, 0.5]}, index=n.snapshots)
    write_network_record(n, path)
    return path


WIND_SUPPLY = [100.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


def part_time_wind_record(path: Path) -> Path:
    """A 100 MW load over 8 hours, met by wind in the first 2 and by gas after.

    An `oil` generator never runs.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=8, freq="h"))
    n.add("Bus", "grid", carrier="AC")
    n.add("Load", "demand", bus="grid", p_set=100)
    for carrier in ("wind", "gas", "oil"):
        n.add(
            "Generator", carrier, bus="grid", carrier=carrier, p_nom=100, p_nom_opt=100
        )
    n.generators_t.p = pd.DataFrame(
        {"wind": WIND_SUPPLY, "gas": [100 - w for w in WIND_SUPPLY], "oil": 0.0},
        index=n.snapshots,
    )
    n.loads_t.p = pd.DataFrame({"demand": 100.0}, index=n.snapshots)
    write_network_record(n, path)
    return path


def stores_record(path: Path, **stores: float | list[float]) -> Path:
    """A solved network in one country with stores per carrier, of the given MWh.

    `float("inf")` is a store without a limit. Each store sits on a bus of its
    own carrier.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "oil", *stores])
    n.add("Bus", "grid", carrier="AC", country="DE")
    n.add("Load", "demand", bus="grid", p_set=10)
    n.add("Generator", "oil", bus="grid", carrier="oil", p_nom=20, marginal_cost=1)
    for carrier, e_nom in stores.items():
        n.add("Bus", carrier, carrier=carrier, country="DE")
        for i, size in enumerate(e_nom if isinstance(e_nom, list) else [e_nom]):
            name = f"{carrier} {i}" if i else carrier
            n.add("Store", name, bus=carrier, carrier=carrier, e_nom=size)
    write_network_record(solved(n), path)
    return path


def charger_record(path: Path) -> Path:
    """A solved wind farm beside an electric car charger with an availability series.

    The farm offers 140 MWh and curtails 96 MWh of it. The charger could move
    3,600 MWh and leaves 3,596 MWh unused.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=4, freq="h"))
    n.add("Carrier", ["AC", "wind", "EV battery", "BEV charger"])
    n.add("Bus", "grid", carrier="AC")
    n.add("Bus", "cars", carrier="EV battery")
    n.add("Load", "demand", bus="grid", p_set=10)
    n.add("Load", "driving", bus="cars", p_set=1)
    n.add(
        "Generator",
        "wind",
        bus="grid",
        carrier="wind",
        p_nom=100,
        marginal_cost=1,
        p_max_pu=[0.5, 0.2, 0.5, 0.2],
    )
    n.add(
        "Link",
        "charger",
        bus0="grid",
        bus1="cars",
        carrier="BEV charger",
        p_nom=1000,
        p_max_pu=[1.0, 0.8, 1.0, 0.8],
    )
    write_network_record(solved(n), path)
    return path
