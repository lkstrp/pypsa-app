"""The compare source at the render seam: each form's frame, encoding and row
order, the relative modes, the notes and the payload fields.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.registry import (
    SOURCES,
    binding_of,
    lint_of,
    render_definition,
)
from pypsa_app.backend.services.charts.sectors import SECTORS
from pypsa_app.backend.services.charts.sources.compare import waterfall_crosses_zero
from pypsa_app.backend.workdir.conversion import convert_to_record
from tests.backend.services.charts.helpers import (
    WIND_SUPPLY,
    bound_over,
    part_time_wind_record,
    stamped_copy,
    stores_record,
)
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload
    from tests.recordstats.fixtures import FixtureStore

# Several tests read the same payload, which no test edits.
_DRAWN: dict[str, ChartPayload] = {}


def render(ids: Sequence[str], records: Sequence[Path], **fields: Any) -> ChartPayload:
    raw = {"source": "compare", "networks": list(ids), **fields}
    key = json.dumps([raw, [str(r) for r in records]], sort_keys=True)
    if key not in _DRAWN:
        _DRAWN[key] = render_definition(
            parse_definition(raw),
            bound_over("records", dict(zip(ids, records, strict=True))),
        )
    return _DRAWN[key]


def frame(payload: ChartPayload) -> pd.DataFrame:
    data = payload.data
    return pd.DataFrame(data.rows, columns=data.columns)


def enc(payload: ChartPayload) -> dict[str, Any]:
    return payload.data.encoding.model_dump(
        exclude={"series_specs", "reference_lines", "layout"}
    )


def test_the_source_is_registered_after_statistics() -> None:
    assert SOURCES["compare"].name == "compare"
    assert list(SOURCES)[:2] == ["statistics", "compare"]


@group_of("scenarios")
def test_stacked_columns_encoding_and_order(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"metric": "system_cost"})
    out = frame(payload)
    assert list(out.columns) == ["network", "sector", "value"]
    assert enc(payload) == {
        "x": "network",
        "series": "sector",
        "time": False,
        "facet": None,
        "facet_axes": "shared",
        "x_order": None,
    }
    assert list(dict.fromkeys(out["network"])) == f.networks
    for _, part in out.groupby("network", sort=False):
        seen = [s for s in part["sector"] if s in SECTORS]
        assert seen == sorted(seen, key=SECTORS.index)
    assert payload.reference == f.networks[0]
    assert payload.ordinal is False
    assert payload.unit == "currency"


@group_of("scenarios")
def test_by_none_drops_the_group_column(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"by": "none"})
    out = frame(payload)
    assert list(out.columns) == ["network", "value"]
    assert enc(payload)["series"] is None
    assert list(out["network"]) == f.networks


@group_of("scenarios")
def test_cost_type_splits_into_capital_and_operational(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"by": "cost_type"})
    out = frame(payload)
    assert set(out["cost_type"]) == {"capital", "operational"}
    whole = frame(render(f.networks, f.records, query={"by": "none"}))
    summed = out.groupby("network", sort=False)["value"].sum()
    assert summed.to_numpy() == pytest.approx(whole["value"].to_numpy(), rel=1e-6)


@group_of("scenarios")
def test_sector_filter_keeps_those_rows(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"sector": ["Heat", "Hydrogen"]})
    assert set(frame(payload)["sector"]) == {"Heat", "Hydrogen"}


@group_of("scenarios")
def test_share_sums_to_one_hundred_per_member(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"relative": "share"})
    out = frame(payload)
    assert payload.unit == "%"
    totals = out.groupby("network")["value"].sum()
    assert totals.to_numpy() == pytest.approx([100.0] * len(f.networks))
    assert out["value"].max() <= 100


@group_of("scenarios")
def test_share_drops_negative_rows_with_a_note(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        query={"metric": "energy_balance", "bus_carrier": "AC", "relative": "share"},
    )
    out = frame(payload)
    assert (out["value"] >= 0).all()
    assert any("negative rows dropped" in n for n in payload.notes)
    assert out.groupby("network")["value"].sum().to_numpy() == pytest.approx(100.0)


@group_of("scenarios")
def test_delta_change_against_the_first_member(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, form="delta")
    out = frame(payload)
    assert list(out.columns) == ["network", "sector", "value", "change"]
    assert f.networks[0] not in set(out["network"])
    assert list(dict.fromkeys(out["network"])) == f.networks[1:]
    base = frame(render(f.networks, f.records)).set_index(["network", "sector"])[
        "value"
    ]
    for row in out.itertuples():
        ref = base.get((f.networks[0], row.sector), 0.0)
        assert row.change == pytest.approx(row.value - ref)


@group_of("scenarios")
def test_delta_against_an_explicit_reference(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    last = f.networks[-1]
    payload = render(f.networks, f.records, form="delta", query={"reference": last})
    out = frame(payload)
    assert last not in set(out["network"])
    assert payload.reference == last
    base = frame(render(f.networks, f.records)).set_index(["network", "sector"])[
        "value"
    ]
    for row in out.itertuples():
        assert row.change == pytest.approx(
            row.value - base.get((last, row.sector), 0.0)
        )


@group_of("scenarios")
def test_percent_change_is_taken_of_the_reference_net_total(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    absolute = frame(render(f.networks, f.records, form="delta"))
    payload = render(
        f.networks, f.records, form="delta", query={"relative": "percent_change"}
    )
    out = frame(payload)
    total = frame(render(f.networks, f.records, query={"by": "none"})).iloc[0]["value"]
    assert payload.unit == "%"
    assert out["change"].to_numpy() == pytest.approx(
        absolute["change"].to_numpy() / abs(total) * 100
    )


@group_of("comparison")
def test_two_member_waterfall_changes_sum_to_the_totals_difference(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    query = {"by": "carrier", "relative": "change"}
    payload = render(f.networks, f.records, form="delta", query=query)
    out = frame(payload)
    totals = frame(render(f.networks, f.records, query={"by": "none"}))["value"]
    assert out["change"].sum() == pytest.approx(totals.iloc[1] - totals.iloc[0])
    assert list(out["change"].abs()) == sorted(out["change"].abs(), reverse=True)
    assert "the bridge would cross zero; drawn as stacked change" not in payload.notes


@group_of("comparison")
def test_a_bridge_that_crosses_zero_is_noted(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    query = {
        "metric": "energy_balance",
        "bus_carrier": "AC",
        "by": "carrier",
        "carrier": ["load", "wind"],
        "relative": "change",
        "reference": f.networks[1],
    }
    payload = render(f.networks, f.records, form="delta", query=query)
    out = frame(payload)
    start = out["value"].sum() - out["change"].sum()
    steps = sorted(out["change"], key=abs, reverse=True)
    assert waterfall_crosses_zero(start, steps)
    assert "the bridge would cross zero; drawn as stacked change" in payload.notes
    faceted = render(
        f.networks, f.records, form="delta", facet="bus_carrier", query=query
    )
    assert "the bridge would cross zero; drawn as stacked change" not in faceted.notes
    assert list(frame(faceted)["carrier"]) == ["load", "wind"]  # group order kept


@pytest.mark.parametrize(
    ("start", "steps", "crosses"),
    [
        (10.0, [-4.0, -4.0], False),
        (10.0, [-4.0, -8.0], True),
        (-1.0, [5.0], True),
        (0.0, [3.0, -3.0], False),
        (5.0, [-5.0, -5.0], True),
        (5.0, [-5.0, 5.0], False),
    ],
)
def test_waterfall_crosses_zero(
    start: float, steps: list[float], *, crosses: bool
) -> None:
    assert waterfall_crosses_zero(start, steps) is crosses


@group_of("scenarios")
def test_dots_are_sorted_by_the_reference(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, form="dots")
    out = frame(payload)
    assert list(out.columns) == ["network", "sector", "value"]
    assert enc(payload) == {
        "x": "sector",
        "series": "network",
        "time": False,
        "facet": None,
        "facet_axes": "shared",
        "x_order": None,
    }
    ref = out[out["network"] == f.networks[0]]
    assert list(ref["value"]) == sorted(ref["value"], reverse=True)
    assert list(dict.fromkeys(out["sector"])) == list(ref["sector"])
    assert set(out["network"]) == set(f.networks)


@group_of("scenarios")
def test_dots_omit_the_reference_in_change_mode(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    out = frame(
        render(f.networks, f.records, form="dots", query={"relative": "change"})
    )
    assert f.networks[0] not in set(out["network"])
    assert "change" in out.columns
    first = out[out["network"] == f.networks[1]]
    assert list(first["change"]) == sorted(first["change"], reverse=True)


@group_of("comparison")
def test_a_member_without_the_bus_carrier_is_noted(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    payload = render(f.networks, f.records, query={"bus_carrier": "heat"})
    assert frame(payload).empty
    assert [f"{n} has no heat" for n in f.networks] == payload.notes


@group_of("scenarios")
def test_a_member_that_books_no_emissions_is_noted(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        query={"metric": "emissions", "by": "carrier", "carrier": "onwind"},
    )
    data = frame(payload)
    assert list(data["network"]) == f.networks
    assert (data["value"] == 0).all()
    own = [n for n in payload.notes if n.endswith("books no emissions")]
    assert own == [f"{n} books no emissions" for n in f.networks]


def _one_bus_record(
    folder: Path,
    name: str,
    *,
    wind: bool,
    solve: bool,
    gas_p_nom: float = 200,
    spare_bus: bool = False,
    committable: bool = False,
    start: str = "2030-01-01",
    idle: int = 0,
) -> Path:
    """Convert a one-bus network that burns gas, or runs on free wind when asked.

    `spare_bus` adds a second bus that nothing is attached to. `committable` gives
    the gas plant unit commitment, so the solve returns no prices. `idle` adds that
    many plants without capacity, each of its own carrier.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range(start, periods=4, freq="h"))
    n.add("Carrier", "gas", co2_emissions=0.2)
    n.add("Carrier", ["wind", "AC"])
    n.add("Bus", "b", carrier="AC")
    if spare_bus:
        n.add("Bus", "spare", carrier="AC")
    n.add("Load", "l", bus="b", p_set=100)
    n.add(
        "Generator",
        "g",
        bus="b",
        carrier="gas",
        p_nom=gas_p_nom,
        marginal_cost=50,
        efficiency=0.5,
        committable=committable,
    )
    if wind:
        n.add("Generator", "w", bus="b", carrier="wind", p_nom=200)
    for i in range(idle):
        n.add("Carrier", f"idle{i}")
        n.add("Generator", f"idle{i}", bus="b", carrier=f"idle{i}")
    if solve:
        status = n.optimize(solver_name="highs", log_to_console=False)
        assert status == ("ok", "optimal")
    source = folder / f"{name}.nc"
    n.export_to_netcdf(source)
    record = folder / f"{name}.record"
    convert_to_record(
        source,
        record,
        staging_root=folder / "staging",
        origin="converted",
        source_path=None,
        run_id=None,
        display_name=name,
        replace=True,
        currency=None,
    )
    return record


@pytest.mark.parametrize("solved", [True, False], ids=["solved", "unsolved"])
@pytest.mark.parametrize("by", ["carrier", "none"])
def test_a_zero_member_is_drawn(tmp_path: Path, by: str, solved: bool) -> None:  # noqa: FBT001
    ids = ["gas", "wind"]
    records = [
        _one_bus_record(tmp_path, "gas", wind=False, solve=True),
        _one_bus_record(tmp_path, "wind", wind=True, solve=solved),
    ]
    query = {"metric": "emissions", "by": by}
    stacked = frame(render(ids, records, query=query))
    delta = frame(render(ids, records, form="delta", query=query))
    values = dict(zip(stacked["network"], stacked["value"], strict=True))
    if not solved:
        assert values == pytest.approx({"gas": 160.0})
        assert delta.empty
        return
    assert values == pytest.approx({"gas": 160.0, "wind": 0.0})
    assert list(delta["network"]) == ["wind"]
    assert list(delta["change"]) == pytest.approx([-160.0])


@pytest.mark.parametrize("solved", [True, False], ids=["solved", "unsolved"])
@pytest.mark.parametrize("curve", ["duration", "monthly"])
def test_a_zero_member_gets_a_line(tmp_path: Path, curve: str, solved: bool) -> None:  # noqa: FBT001
    records = [
        _one_bus_record(tmp_path, "gas", wind=False, solve=True),
        _one_bus_record(tmp_path, "wind", wind=True, solve=solved),
    ]
    window = {"start": "2030-01-01T01:00:00", "end": "2030-01-01T03:00:00"}
    query = {"metric": "emissions", "curve": curve, "window": window}
    out = frame(render(["gas", "wind"], records, form="lines", query=query))
    time = "month" if curve == "monthly" else "snapshot"
    gas, wind = (out[out["network"] == n] for n in ("gas", "wind"))
    assert len(gas) == (1 if curve == "monthly" else 2)
    assert list(wind[time]) == (list(gas[time]) if solved else [])
    assert (wind["value"] == 0).all()


def test_an_idle_plant_has_a_zero_capacity_factor(tmp_path: Path) -> None:
    records = [
        _one_bus_record(tmp_path, "gas", wind=False, solve=True),
        _one_bus_record(tmp_path, "wind", wind=True, solve=True),
    ]
    query = {"metric": "capacity_factor", "by": "carrier", "carrier": "gas"}
    data = frame(render(["gas", "wind"], records, query=query))
    values = dict(zip(data["network"], data["value"], strict=True))
    assert values == pytest.approx({"gas": 0.5, "wind": 0.0})


def test_an_unsolved_member_without_installed_capacity_is_drawn(
    tmp_path: Path,
) -> None:
    records = [
        _one_bus_record(tmp_path, "built", wind=False, solve=False),
        _one_bus_record(tmp_path, "empty", wind=False, solve=False, gas_p_nom=0),
    ]
    query = {"metric": "installed_capacity", "by": "carrier"}
    data = frame(render(["built", "empty"], records, query=query))
    values = dict(zip(data["network"], data["value"], strict=True))
    assert values == pytest.approx({"built": 200.0, "empty": 0.0})


@pytest.mark.parametrize("solved", [True, False], ids=["solved", "unsolved"])
def test_a_zero_price_is_drawn(tmp_path: Path, solved: bool) -> None:  # noqa: FBT001
    records = [
        _one_bus_record(tmp_path, "gas", wind=False, solve=True),
        _one_bus_record(tmp_path, "wind", wind=True, solve=solved, spare_bus=True),
    ]
    query = {"metric": "prices", "by": "none"}
    data = frame(render(["gas", "wind"], records, query=query))
    values = dict(zip(data["network"], data["value"], strict=True))
    assert values == pytest.approx({"gas": 50.0} | ({"wind": 0.0} if solved else {}))
    query = {"metric": "prices", "bus_carrier": "AC"}
    lines = frame(render(["gas", "wind"], records, form="lines", query=query))
    assert set(lines["network"]) == set(values)


@pytest.mark.parametrize("metric", ["prices", "revenue", "market_value"])
def test_a_solve_without_prices_is_left_out(tmp_path: Path, metric: str) -> None:
    records = [
        _one_bus_record(tmp_path, "gas", wind=False, solve=True),
        _one_bus_record(tmp_path, "milp", wind=False, solve=True, committable=True),
    ]
    query = {"metric": metric, "by": "carrier"}
    payload = render(["gas", "milp"], records, query=query)
    assert set(frame(payload)["network"]) == {"gas"}
    assert "milp holds no prices" in payload.notes
    query = {"metric": metric, "bus_carrier": "AC"}
    lines = frame(render(["gas", "milp"], records, form="lines", query=query))
    assert set(lines["network"]) == {"gas"}


@pytest.mark.parametrize("form", ["stacked", "delta", "lines"])
def test_a_member_outside_the_window_is_left_out(tmp_path: Path, form: str) -> None:
    records = [
        _one_bus_record(tmp_path, "gas", wind=False, solve=True),
        _one_bus_record(tmp_path, "later", wind=False, solve=True, start="2040-01-01"),
    ]
    window = {"start": "2030-01-01T00:00:00", "end": "2031-01-01T00:00:00"}
    query = {"metric": "emissions", "window": window}
    payload = render(["gas", "later"], records, form=form, query=query)
    drawn = set(frame(payload)["network"])
    assert drawn == (set() if form == "delta" else {"gas"})
    assert "later has no snapshots in the window" in payload.notes
    assert "later books no emissions" not in payload.notes


@pytest.mark.parametrize("by", ["carrier", "none"])
def test_members_that_are_all_zero_are_drawn(tmp_path: Path, by: str) -> None:
    ids = ["one", "two"]
    records = [_one_bus_record(tmp_path, n, wind=True, solve=True) for n in ids]
    query = {"metric": "emissions", "by": by}
    stacked = frame(render(ids, records, query=query))
    assert set(stacked["network"]) == set(ids)
    assert (stacked["value"] == 0).all()
    if by == "carrier":
        assert set(stacked["carrier"]) == {"gas", "wind"}
    delta = frame(render(ids, records, form="delta", query=query))
    assert set(delta["network"]) == {"two"}
    assert (delta["change"] == 0).all()


@pytest.mark.parametrize("count", [MAX_SERIES, MAX_SERIES + 1])
def test_all_zero_groups_fold_only_above_the_limit(tmp_path: Path, count: int) -> None:
    # gas is one of the carriers
    record = _one_bus_record(
        tmp_path, "one", wind=False, solve=False, gas_p_nom=0, idle=count - 1
    )
    query = {"metric": "installed_capacity", "by": "carrier"}
    payload = render(["one", "two"], [record, record], query=query)
    carriers = set(frame(payload)["carrier"])
    assert len(carriers) == MAX_SERIES
    assert ("Other" in carriers) == (count > MAX_SERIES)


def _stamped(
    store: FixtureStore, tmp_path: Path, codes: tuple[str, str]
) -> tuple[list[str], list[Path]]:
    f = store.get("comparison")
    return f.networks, [
        stamped_copy(record, tmp_path / f"{i}.record", code)
        for i, (record, code) in enumerate(zip(f.records, codes, strict=True))
    ]


@group_of("comparison")
def test_mixed_currency_stamps_are_refused(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    ids, records = _stamped(stats_fixtures, tmp_path, ("EUR", "USD"))
    with pytest.raises(UnprocessableError, match="EUR and USD"):
        render(ids, records, query={"metric": "capex"})


@group_of("comparison")
def test_matching_currency_stamps_letter_the_unit(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    ids, records = _stamped(stats_fixtures, tmp_path, ("EUR", "EUR"))
    assert render(ids, records, query={"metric": "capex"}).unit == "EUR"


@group_of("pathway")
def test_ordinal_follows_the_horizons(stats_fixtures: FixtureStore) -> None:
    pathway = stats_fixtures.get("pathway")
    rising = render(pathway.networks, pathway.records)
    assert rising.ordinal is True
    assert rising.reference == pathway.networks[0]
    assert render(pathway.networks[::-1], pathway.records[::-1]).ordinal is False


@group_of("pathway")
def test_facet_by_horizon_draws_a_panel_per_horizon(
    stats_fixtures: FixtureStore,
) -> None:
    pathway = stats_fixtures.get("pathway")
    payload = render(pathway.networks, pathway.records, facet="horizon")
    assert set(frame(payload)["horizon"]) == {"2030", "2040", "2050"}
    assert enc(payload)["facet"] == "horizon"


@group_of("scenarios")
def test_facet_by_horizon_needs_a_horizon_on_every_member(
    stats_fixtures: FixtureStore,
) -> None:
    scenarios = stats_fixtures.get("scenarios")
    with pytest.raises(UnprocessableError, match="horizon"):
        render(scenarios.networks, scenarios.records, facet="horizon")


@group_of("comparison")
def test_a_faceted_two_member_delta_is_not_bridged(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    payload = render(
        f.networks,
        f.records,
        form="delta",
        facet="bus_carrier",
        query={"by": "carrier", "relative": "change"},
    )
    assert enc(payload)["facet"] == "bus_carrier"
    assert not any("bridge" in note for note in payload.notes)


@group_of("scenarios")
def test_fold_keeps_a_carrier_that_is_large_in_one_member_only(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    query = {"by": "carrier"}
    full = frame(render(f.networks, f.records, query=query))
    per_member = full.pivot_table(index="carrier", columns="network", values="value")
    peaks = per_member.abs().max(axis=1).sort_values(ascending=False)
    keep = 3
    payload = render(f.networks, f.records, query=query, fold=keep)
    kept = set(frame(payload)["carrier"]) - {"Other"}
    assert kept == set(peaks.index[:keep])
    assert frame(payload)["carrier"].iloc[-1] == "Other"
    assert any("into Other" in n for n in payload.notes)


@group_of("scenarios")
def test_fold_on_dots_drops_the_rest(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks, f.records, form="dots", query={"by": "carrier"}, fold=2
    )
    out = frame(payload)
    assert "Other" not in set(out["carrier"])
    assert out["carrier"].nunique() == 2
    assert any("dropped" in n for n in payload.notes)


@group_of("scenarios")
def test_lines_duration_shape(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        form="lines",
        query={"metric": "supply", "bus_carrier": "AC"},
    )
    out = frame(payload)
    assert list(out.columns) == ["network", "snapshot", "value"]
    assert enc(payload) == {
        "x": "snapshot",
        "series": "network",
        "time": True,
        "facet": None,
        "facet_axes": "shared",
        "x_order": None,
    }
    assert list(dict.fromkeys(out["network"])) == f.networks
    counts = out.groupby("network")["snapshot"].nunique()
    assert (counts == counts.iloc[0]).all()
    assert out.duplicated(["network", "snapshot"]).sum() == 0


def test_duration_lines_keep_the_hours_at_zero(tmp_path: Path) -> None:
    ids = ["a", "b"]
    records = [part_time_wind_record(tmp_path / f"{i}.record") for i in ids]
    out = frame(
        render(
            ids,
            records,
            form="lines",
            query={"metric": "supply", "carrier": "wind", "curve": "duration"},
        )
    )
    for member in ids:
        values = out.loc[out["network"] == member, "value"]
        assert sorted(values, reverse=True) == WIND_SUPPLY


@group_of("scenarios")
def test_lines_monthly_shape_on_prices(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        form="lines",
        query={"metric": "prices", "bus_carrier": "AC", "curve": "monthly"},
    )
    out = frame(payload)
    assert list(out.columns) == ["network", "month", "value"]
    assert enc(payload) == {
        "x": "month",
        "series": "network",
        "time": False,
        "facet": None,
        "facet_axes": "shared",
        "x_order": None,
    }
    assert set(out["month"]) <= {
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    }
    assert payload.unit == "currency / MWh"


@group_of("multi_period")
def test_an_asked_period_reaches_the_members(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("multi_period")
    query = {"metric": "supply", "by": "none", "period": 2099}
    with pytest.raises(UnprocessableError, match="no investment period 2099"):
        render(["a", "b"], f.records * 2, query=query)


@group_of("scenarios")
def test_the_lint_names_the_members_the_reference_and_a_refused_form(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    raw = {
        "source": "compare",
        "form": "delta",
        "networks": list(f.networks),
        "query": {"relative": "percent_change"},
    }
    definition = parse_definition(raw)
    payload = render_definition(
        definition, bound_over("records", dict(zip(f.networks, f.records, strict=True)))
    )
    lint = lint_of(definition, payload)
    [note] = [n for n in lint.notes if n.startswith("compare: ")]
    prefix = f"compare: {len(f.networks)} members, reference {f.networks[0]}; "
    assert note.startswith(prefix)
    assert "stacked (relative" in note


@group_of("scenarios")
@pytest.mark.parametrize("field", ["window", "carrier", "bus_carrier", "by", "storage"])
def test_the_scorecard_refuses_a_query_it_ignores(
    stats_fixtures: FixtureStore, field: str
) -> None:
    f = stats_fixtures.get("scenarios")
    value = {"window": {"start": "2030-01-01", "end": "2030-01-02"}, "by": "carrier"}
    query = {field: value.get(field, True if field == "storage" else "AC")}
    with pytest.raises(UnprocessableError, match="reads fixed indicators"):
        render(f.networks, f.records, form="scorecard", query=query)


@pytest.mark.parametrize("name", list(SOURCES))
def test_binding_of_follows_the_source(name: str) -> None:
    definition: Any = SimpleNamespace(source=name)
    expected = "files" if name in {"grid", "geometry", "table"} else "records"
    assert binding_of(definition) == expected


INF = float("inf")
NO_CO2_LIMIT = "co2 has no limit and is left out"


def storage_figure(
    tmp_path: Path, *stores: dict[str, Any], form: str = "stacked", **query: Any
) -> ChartPayload:
    """Storage capacity of members `a`, `b`, ... holding `stores`."""
    ids = list("abc"[: len(stores)])
    records = [
        stores_record(tmp_path / i, **own) for i, own in zip(ids, stores, strict=True)
    ]
    query = {"metric": "optimal_capacity", "storage": True, **query}
    return render(ids, records, form=form, query=query)


def limits(payload: ChartPayload) -> list[str]:
    return [n for n in payload.notes if "limit" in n]


def values(payload: ChartPayload, column: str = "value") -> dict[tuple[str, ...], Any]:
    """`{(network, group): value}`, the group missing for `by: none`."""
    out = frame(payload)
    keys = [c for c in out.columns if c not in ("value", "change")]
    return dict(
        zip(out[keys].itertuples(index=False, name=None), out[column], strict=True)
    )


def test_an_unlimited_store_leaves_the_compared_values(tmp_path: Path) -> None:
    stores = {"co2": INF, "gas": 500.0, "H2": 50.0}
    payload = storage_figure(tmp_path, stores, stores, by="carrier")
    assert values(payload) == {
        ("a", "gas"): 500.0,
        ("a", "H2"): 50.0,
        ("b", "gas"): 500.0,
        ("b", "H2"): 50.0,
    }
    assert limits(payload) == [NO_CO2_LIMIT]


def test_a_total_sums_what_has_a_limit(tmp_path: Path) -> None:
    stores = {"co2": INF, "gas": 500.0, "H2": 50.0}
    payload = storage_figure(tmp_path, stores, stores, by="none")
    assert values(payload) == {("a",): 550.0, ("b",): 550.0}


@pytest.mark.parametrize(
    ("by", "drawn", "left_out"),
    [
        ("none", {("a",): 550.0, ("b",): 500.0}, "part of gas"),
        ("carrier", {("a", "H2"): 50.0, ("b", "gas"): 500.0}, "gas"),
    ],
    ids=["none", "carrier"],
)
def test_only_a_total_keeps_the_limited_store_beside_an_unlimited_one(
    tmp_path: Path, by: str, drawn: dict[tuple[str, ...], float], left_out: str
) -> None:
    stores = {"gas": [INF, 500.0], "H2": 50.0}
    payload = storage_figure(tmp_path, stores, {"gas": 500.0}, by=by)
    assert values(payload) == drawn
    assert limits(payload) == [f"a: {left_out} has no limit and is left out"]


def test_a_sector_keeps_its_stores_with_a_limit(tmp_path: Path) -> None:
    stores = {"co2": INF, "co2 sequestered": 250.0, "gas": 500.0}
    payload = storage_figure(tmp_path, stores, stores, by="sector")
    assert values(payload)["a", "Carbon"] == 250.0
    assert values(payload)["b", "Carbon"] == 250.0


@pytest.mark.parametrize(
    ("form", "query"),
    [("delta", {}), ("dots", {"relative": "change"})],
    ids=["delta", "dots"],
)
def test_a_store_unlimited_in_one_member_is_no_change(
    tmp_path: Path, form: str, query: dict[str, Any]
) -> None:
    payload = storage_figure(
        tmp_path,
        {"gas": INF, "H2": 50.0},
        {"gas": 500.0, "H2": 80.0},
        form=form,
        by="carrier",
        **query,
    )
    assert values(payload, "change") == {("b", "H2"): 30.0}
    assert limits(payload) == ["a: gas has no limit and is left out"]


def test_an_unlimited_store_leaves_the_change_of_another_member(
    tmp_path: Path,
) -> None:
    payload = storage_figure(
        tmp_path,
        {"gas": 500.0, "H2": 50.0},
        {"gas": INF, "H2": 50.0},
        {"gas": 800.0, "H2": 50.0},
        form="delta",
        by="carrier",
        relative="percent_change",
    )
    assert values(payload, "change") == {
        ("b", "H2"): 0.0,
        ("c", "gas"): pytest.approx(300 / 550 * 100),
        ("c", "H2"): 0.0,
    }


def test_a_store_unlimited_in_one_member_is_noted_with_it(tmp_path: Path) -> None:
    payload = storage_figure(
        tmp_path, {"gas": 500.0, "H2": 50.0}, {"gas": INF, "H2": 50.0}, by="carrier"
    )
    assert values(payload) == {
        ("a", "gas"): 500.0,
        ("a", "H2"): 50.0,
        ("b", "H2"): 50.0,
    }
    assert limits(payload) == ["b: gas has no limit and is left out"]


@pytest.mark.parametrize(
    ("by", "drawn"),
    [
        ("none", {("a",): 550.0}),
        ("carrier", {("a", "gas"): 500.0, ("a", "H2"): 50.0, ("b", "H2"): 0.0}),
    ],
    ids=["none", "carrier"],
)
def test_a_member_with_only_an_unlimited_store_is_not_zero_there(
    tmp_path: Path, by: str, drawn: dict[tuple[str, ...], float]
) -> None:
    payload = storage_figure(tmp_path, {"gas": 500.0, "H2": 50.0}, {"gas": INF}, by=by)
    assert values(payload) == drawn
    assert limits(payload) == ["b: gas has no limit and is left out"]


def test_a_member_without_storage_changes_from_a_partly_unlimited_total(
    tmp_path: Path,
) -> None:
    payload = storage_figure(
        tmp_path, {"co2": INF, "gas": 500.0}, {}, form="delta", by="none"
    )
    assert values(payload, "change") == {("b",): -500.0}
    assert limits(payload) == ["a: co2 has no limit and is left out"]


@pytest.mark.parametrize(
    ("by", "group"), [("none", ()), ("sector", ("Carbon",))], ids=["none", "sector"]
)
def test_a_member_with_only_an_unlimited_store_changes_to_zero(
    tmp_path: Path, by: str, group: tuple[str, ...]
) -> None:
    payload = storage_figure(
        tmp_path,
        {"co2": INF, "co2 sequestered": 250.0},
        {"co2": INF},
        form="delta",
        by=by,
    )
    assert values(payload, "change") == {("b", *group): -250.0}
    assert limits(payload) == [NO_CO2_LIMIT]


def test_a_total_without_a_common_limited_store_has_no_change(tmp_path: Path) -> None:
    payload = storage_figure(
        tmp_path, {"co2": INF}, {"co2": 7.0}, form="delta", by="none"
    )
    assert values(payload, "change") == {}
    assert limits(payload) == ["a: co2 has no limit and is left out"]
