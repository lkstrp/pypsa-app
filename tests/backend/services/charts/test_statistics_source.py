"""The statistics source: the encoding, the table payload of its six forms and
the registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    CompareChart,
    Encoding,
    StatisticsChart,
    TableChart,
)
from pypsa_app.backend.services.charts import limits
from pypsa_app.backend.services.charts.encoding import (
    MAX_SERIES,
    assign_encoding,
)
from pypsa_app.backend.services.charts.recipes import NetworkSet, recipe
from pypsa_app.backend.services.charts.registry import SOURCES, render_definition
from pypsa_app.backend.services.charts.sources import statistics as statistics_source
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsFrame, StatisticsParams
from tests.backend.services.charts.helpers import (
    WIND_SUPPLY,
    bound_over,
    part_time_wind_record,
    render_payload,
    stores_record,
    synthetic,
)
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import timed_network

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


E2E_FIXTURES = Path(__file__).resolve().parents[4] / "e2e" / "fixtures"
NO_TIME = 'needs a time axis: set groupby_time="none" or a step'
BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
    "groupby_time": "none",
}


def render(store: FixtureStore, fixture: str, params: dict[str, Any]) -> dict[str, Any]:
    """Render `params`, whose `kind` entry (if any) names the form."""
    query = {k: v for k, v in params.items() if k != "kind"}
    return render_form(store, fixture, params.get("kind"), query)


def render_form(
    store: FixtureStore, fixture: str, form: str | None, query: dict[str, Any]
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload("statistics", query, f.records, f.networks, form).model_dump()


def column(payload: dict[str, Any], name: str) -> list[Any]:
    """One column of the table payload, in row order."""
    data = payload["data"]
    at = data["columns"].index(name)
    return [row[at] for row in data["rows"]]


def encoding(**fields: Any) -> dict[str, Any]:
    return {
        "x": None,
        "series": None,
        "time": False,
        "facet": None,
        "facet_axes": "shared",
        "x_order": None,
        "series_specs": {},
        "reference_lines": [],
        "layout": "overlay",
        **fields,
    }


@group_of("ac_dc_meshed")
def test_capacity_bar_has_carrier_on_x_and_no_series(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    data = spec["data"]
    assert data["kind"] == "table"
    assert data["encoding"] == encoding(x="carrier")
    assert data["columns"] == ["carrier", "value"]
    carriers = column(spec, "carrier")
    assert len(carriers) == len(set(carriers))
    assert spec["unit"] == "MW"
    assert "gas" in spec["carriers"]
    assert set(spec["carriers"]) == set(carriers)


@group_of("comparison")
def test_two_network_comparison_gives_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render(
        stats_fixtures,
        "comparison",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["data"]["encoding"] == encoding(x="carrier", series="network")
    assert spec["data"]["columns"] == ["network", "carrier", "value"]
    assert set(column(spec, "network")) == set(f.networks)


@group_of("ac_dc_meshed")
def test_energy_balance_area_keeps_the_withdrawal_sign(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
            "kind": "area",
        },
    )
    assert spec["data"]["encoding"] == encoding(x="step", series="carrier", time=True)
    assert spec["data"]["columns"] == ["carrier", "step", "value"]
    rows = spec["data"]["rows"]
    load = [v for carrier, _, v in rows if carrier == "load"]
    assert load
    assert any(v is not None and v < 0 for v in load)


@group_of("ac_dc_meshed")
def test_snapshot_time_on_x(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "none",
            "kind": "line",
        },
    )
    assert spec["data"]["encoding"] == encoding(
        x="snapshot", series="carrier", time=True
    )
    stamps = column(spec, "snapshot")
    assert all(isinstance(t, str) and "T" in t for t in stamps)
    assert stamps[0] == pd.Timestamp(stamps[0]).isoformat()


@group_of("comparison")
def test_three_multi_valued_dimensions_refused_naming_the_leftover(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(UnprocessableError, match="network") as raised:
        render(
            stats_fixtures,
            "comparison",
            {
                "metric": "installed_capacity",
                "groupby": ["carrier", "bus_carrier"],
                "kind": "bar",
            },
        )
    assert "filter each down to one value" in raised.value.detail
    f = stats_fixtures.get("comparison")
    query = {
        "metric": "installed_capacity",
        "groupby": ["carrier", "bus", "bus_carrier"],
    }
    with pytest.raises(UnprocessableError, match="bus_carrier"):
        render_payload("statistics", query, f.records[:1], f.networks[:1], "bar")


def test_component_collapses_on_additive_metrics() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [1.0, 2.0],
        }
    )
    data, enc, _ = assign_encoding(*synthetic(frame, groupby=["carrier"]))
    assert list(data["value"]) == [3.0]
    assert enc.x == "carrier"
    assert enc.series is None


def test_component_kept_when_grouped() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "wind"],
            "value": [1.0, 2.0],
        }
    )
    data, enc, _ = assign_encoding(*synthetic(frame, groupby=False))
    assert len(data) == 2
    assert (enc.x, enc.series) == ("component", "carrier")


def test_capacity_factor_refuses_component_sum() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [0.5, 0.2],
        }
    )
    with pytest.raises(UnprocessableError, match="set groupby=false") as raised:
        assign_encoding(
            *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
        )
    assert "filter components down to one" in raised.value.detail
    assert "add component" not in raised.value.detail


def test_capacity_factor_single_component_is_fine() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Generator"],
            "carrier": ["gas", "wind"],
            "value": [0.5, 0.2],
        }
    )
    data, _, _ = assign_encoding(
        *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
    )
    assert len(data) == 2


def test_single_valued_dimensions_do_not_count_and_become_notes() -> None:
    frame = pd.DataFrame(
        {
            "network": ["a", "a", "b", "b"],
            "snapshot": pd.to_datetime(["2025-01-01", "2025-01-02"] * 2),
            "bus_carrier": ["AC"] * 4,
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    data, enc, notes = assign_encoding(*synthetic(frame, groupby=["bus_carrier"]))
    assert (enc.x, enc.series, enc.time) == ("snapshot", "network", True)
    assert "bus_carrier" not in data.columns
    assert notes == ["bus_carrier: AC"]


def test_all_single_valued_frame_keeps_an_x() -> None:
    frame = pd.DataFrame(
        {"carrier": ["gas"], "bus": ["b0"], "value": [1.0]},
    )
    data, enc, notes = assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))
    assert enc.x == "bus"
    assert enc.series is None
    assert "bus" in data.columns
    assert notes == ["carrier: gas"]


def test_empty_frame_refused() -> None:
    frame = pd.DataFrame({"carrier": pd.Series([], dtype="string"), "value": []})
    with pytest.raises(UnprocessableError, match="drop_zero=false"):
        assign_encoding(*synthetic(frame, groupby=["carrier"]))


def test_empty_frame_that_keeps_zeros_is_refused_without_the_zero_hint() -> None:
    frame = pd.DataFrame({"carrier": pd.Series([], dtype="string"), "value": []})
    with pytest.raises(UnprocessableError, match="has no values") as raised:
        assign_encoding(*synthetic(frame, groupby=["carrier"], drop_zero=False))
    assert "drop_zero" not in raised.value.detail


def test_too_many_series_refused_naming_dimension() -> None:
    n = MAX_SERIES + 1
    frame = pd.DataFrame(
        {
            "carrier": ["a"] * n + ["b"] * n,
            "bus": [f"c{i}" for i in range(n)] * 2,
            "value": 1.0,
        }
    )
    with pytest.raises(UnprocessableError, match="filter bus"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))


def test_registry_lists_statistics_with_its_six_forms() -> None:
    assert next(iter(SOURCES)) == "statistics"
    assert list(StatisticsChart.FORMS) == [
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
        "heatmap",
    ]
    assert {n for n, r in StatisticsChart.FORMS.items() if r.needs_time} == {
        "duration_curve",
        "heatmap",
    }
    assert "kind" not in StatisticsChart.model_fields


# --- duration curve and heatmap forms ----------------------------------------


@group_of("ac_dc_meshed")
def test_duration_curve_rows_are_the_unsorted_time_rows(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    assert spec["data"]["encoding"] == encoding(
        x="snapshot", series="carrier", time=True
    )
    assert spec["data"]["columns"] == ["carrier", "snapshot", "value"]
    rows = spec["data"]["rows"]
    per_carrier: dict[str, list[str]] = {}
    for carrier, stamp, _ in rows:
        per_carrier.setdefault(carrier, []).append(stamp)
    assert per_carrier
    for stamps in per_carrier.values():
        # chronological, as the engine returned them: the client sorts by value
        assert stamps == sorted(stamps)
        assert len(stamps) == len(set(stamps))


@group_of("ac_dc_meshed")
def test_duration_marks_become_reference_lines_in_order(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    marks = {"mean": True, "above": [100, 200], "below": [10]}
    payload = render_payload(
        "statistics", BALANCE, f.records, f.networks, "duration_curve", marks=marks
    )
    lines = payload.model_dump()["data"]["encoding"]["reference_lines"]
    assert [(ln["value"], ln["share"]) for ln in lines] == [
        ("mean", None),
        (100, "above"),
        (200, "above"),
        (10, "below"),
    ]


@group_of("comparison")
def test_duration_multi_network_keeps_the_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    # network + snapshot + a retained single-valued bus_carrier: refused
    # before single-valued dimensions stopped counting against the slots.
    spec = render_form(
        stats_fixtures,
        "comparison",
        "duration_curve",
        {**BALANCE, "groupby": ["bus_carrier"]},
    )
    assert spec["data"]["encoding"] == encoding(
        x="snapshot", series="network", time=True
    )
    assert len(set(column(spec, "network"))) == 2
    assert "bus_carrier: AC" in spec["notes"]


def test_duration_curve_keeps_the_hours_at_zero(tmp_path: Path) -> None:
    record = part_time_wind_record(tmp_path / "n.record")
    query = {
        "metric": "supply",
        "filters": {"carrier": "wind"},
        "groupby": ["carrier"],
        "groupby_time": "none",
    }
    spec = render_payload(
        "statistics", query, [record], ["n"], "duration_curve"
    ).model_dump()
    assert sorted(column(spec, "value"), reverse=True) == WIND_SUPPLY


@pytest.mark.parametrize("facet", [None, "sector"])
def test_duration_curve_leaves_out_a_carrier_that_is_always_zero(
    tmp_path: Path, facet: str | None
) -> None:
    record = part_time_wind_record(tmp_path / "n.record")
    groupby = ["carrier"] if facet is None else ["carrier", "bus_carrier"]
    query = {"metric": "supply", "groupby": groupby, "groupby_time": "none"}
    spec = render_payload(
        "statistics", query, [record], ["n"], "duration_curve", facet
    ).model_dump()
    carriers = column(spec, "carrier")
    assert {c: carriers.count(c) for c in carriers} == {"wind": 8, "gas": 8}


def test_duration_curve_row_limit_counts_the_folded_rows(tmp_path: Path) -> None:
    query = {"metric": "supply", "groupby": ["carrier"], "groupby_time": "none"}

    def draw(hours: int) -> dict[str, Any]:
        n = pypsa.Network()
        n.set_snapshots(pd.date_range("2030-01-01", periods=hours, freq="h"))
        n.add("Bus", "grid", carrier="AC")
        for carrier in ("a", "b", "c"):
            n.add("Generator", carrier, bus="grid", carrier=carrier, p_nom=100)
        supply = [10.0] + [0.0] * (hours - 1)
        n.generators_t.p = pd.DataFrame(
            dict.fromkeys(("a", "b", "c"), supply), index=n.snapshots
        )
        record = tmp_path / f"{hours}.record"
        write_network_record(n, record)
        return render_payload(
            "statistics", query, [record], ["n"], "duration_curve", fold=1
        ).model_dump()

    # 3 series before the fold, each with one nonzero hour; 2 series after it
    most_hours = limits.MAX_ROWS // 2
    assert len(column(draw(most_hours), "value")) == limits.MAX_ROWS
    over = f"{limits.MAX_ROWS + 2} rows, above the {limits.MAX_ROWS} limit"
    with pytest.raises(UnprocessableError, match=over):
        draw(most_hours + 1)


@group_of("ac_dc_meshed")
def test_duration_curve_refuses_a_series_without_values(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2030-01-01", "2030-01-02"] * 2),
            "carrier": ["wind", "wind", "gas", "gas"],
            "value": [1.0, 2.0, float("nan"), float("nan")],
        }
    )
    monkeypatch.setattr(
        statistics_source,
        "compute_statistics",
        lambda _q, _r: StatisticsFrame(frame, "MWh", ("snapshot", "carrier")),
    )
    with pytest.raises(UnprocessableError) as raised:
        render_form(
            stats_fixtures,
            "ac_dc_meshed",
            "duration_curve",
            {**BALANCE, "drop_zero": False},
        )
    assert raised.value.detail == "series 'gas' has no values to sort"


def test_price_duration_keeps_zero_and_skips_undefined_scenarios(
    tmp_path: Path,
) -> None:
    n = timed_network()
    n.add("Bus", "grid", carrier="AC")
    n.add("Generator", "supply", bus="grid", carrier="wind", p_nom=10)
    n.add("Load", "demand", bus="grid")
    n.set_scenarios({"available": 0.5, "empty": 0.5})
    n.generators_t.p = pd.DataFrame(
        {("available", "supply"): [1.0, 1.0], ("empty", "supply"): [0.0, 0.0]},
        index=n.snapshots,
    )
    n.loads_t.p = pd.DataFrame(
        {("available", "demand"): [1.0, 1.0], ("empty", "demand"): [0.0, 0.0]},
        index=n.snapshots,
    )
    n.buses_t.marginal_price = pd.DataFrame(
        {("available", "grid"): [0.0, 20.0], ("empty", "grid"): [0.0, 20.0]},
        index=n.snapshots,
    )
    for frame in (n.generators_t.p, n.loads_t.p, n.buses_t.marginal_price):
        frame.columns = frame.columns.set_names(["scenario", "name"])
    record = tmp_path / "n.record"
    write_network_record(n, record)
    spec = render_payload(
        "statistics",
        {
            "metric": "prices",
            "weighting": "load",
            "step": "snapshot",
            "drop_zero": False,
        },
        [record],
        ["n"],
        "duration_curve",
    ).model_dump()
    assert column(spec, "value") == [0.0, 20.0]
    assert "scenario: available" in spec["notes"]


@group_of("ac_dc_meshed")
def test_heatmap_cell_count_is_steps_times_members(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        "heatmap",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
        },
    )
    assert spec["data"]["columns"] == ["carrier", "step", "value"]
    assert spec["data"]["encoding"] == encoding(x="step", series="carrier", time=True)
    steps = set(column(spec, "step"))
    members = set(column(spec, "carrier"))
    assert members
    # unpivoted: one row per (step, member), the client builds the grid
    assert len(spec["data"]["rows"]) == len(steps) * len(members)
    values = [v for v in column(spec, "value") if v is not None]
    assert min(values) < 0 < max(values)


@group_of("ac_dc_meshed")
@pytest.mark.parametrize("form", ["duration_curve", "heatmap"])
@pytest.mark.parametrize("extra", [{}, {"groupby_time": "none"}])
def test_static_metric_refused_up_front(
    stats_fixtures: FixtureStore, form: str, extra: dict[str, Any]
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_form(
            stats_fixtures,
            "ac_dc_meshed",
            form,
            {"metric": "installed_capacity", "groupby": ["carrier"], **extra},
        )
    assert raised.value.detail == (
        "installed_capacity has no time axis; chart a time-resolved metric instead"
    )


@group_of("comparison")
@pytest.mark.parametrize("form", ["duration_curve", "heatmap"])
def test_time_axis_refusal_precedes_dimension_refusal(
    stats_fixtures: FixtureStore, form: str
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_form(
            stats_fixtures,
            "comparison",
            form,
            {"metric": "energy_balance", "groupby": ["carrier"]},
        )
    assert raised.value.detail == NO_TIME


FACET_CAPACITY: dict[str, Any] = {"metric": "optimal_capacity", "groupby": ["carrier"]}


def render_facet(
    store: FixtureStore,
    fixture: str,
    form: str,
    query: dict[str, Any],
    facet: str | None,
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload(
        "statistics", query, f.records, f.networks, form, facet
    ).model_dump()


@group_of("comparison")
def test_two_networks_faceted_by_network_keep_the_network_column(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render_facet(
        stats_fixtures, "comparison", "stacked_bar", FACET_CAPACITY, "network"
    )
    assert spec["data"]["encoding"] == encoding(x="carrier", facet="network")
    assert spec["data"]["columns"] == ["network", "carrier", "value"]
    assert set(column(spec, "network")) == set(f.networks)


@group_of("storage_hvdc")
def test_carrier_facet_with_a_second_groupby_draws_it_as_x(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_facet(
        stats_fixtures,
        "storage_hvdc",
        "stacked_bar",
        {"metric": "optimal_capacity", "groupby": ["carrier", "bus_carrier"]},
        "carrier",
    )
    assert spec["data"]["encoding"] == encoding(x="bus_carrier", facet="carrier")
    panels = set(column(spec, "carrier"))
    assert len(panels) > 1
    # the carrier styles cover the faceted carriers
    assert panels <= set(spec["carriers"])


@group_of("storage_hvdc")
def test_a_facet_outside_the_groupby_is_refused_naming_the_dimensions(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_facet(
            stats_fixtures, "storage_hvdc", "bar", FACET_CAPACITY, "bus_carrier"
        )
    detail = raised.value.detail
    assert "facet 'bus_carrier' is not a dimension of this statistic" in detail
    assert "carrier" in detail
    assert detail.endswith("add bus_carrier to groupby to facet by it")


@group_of("storage_hvdc")
def test_a_structural_facet_advises_more_networks(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_facet(stats_fixtures, "storage_hvdc", "bar", FACET_CAPACITY, "network")
    detail = raised.value.detail
    assert "groupby" not in detail
    assert detail.endswith("select more networks to facet by it")


def test_a_third_dimension_without_a_facet_suggests_one() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "a", "b", "b"],
            "bus": ["x", "y", "x", "y"],
            "bus_carrier": ["p", "q", "p", "q"],
            "snapshot": ["t"] * 4,
            "value": 1.0,
        }
    )
    with pytest.raises(UnprocessableError, match=r"; or facet by one of them$"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus", "bus_carrier"]))


def test_a_facet_sets_the_column_aside_before_the_axis_rule() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "a", "b"],
            "bus": ["x", "x", "y", "y"],
            "bus_carrier": ["p", "p", "p", "p"],
            "value": 1.0,
        }
    )
    data, enc, _ = assign_encoding(
        *synthetic(frame, groupby=["carrier", "bus", "bus_carrier"]), facet="bus"
    )
    assert enc.facet == "bus"
    assert (enc.x, enc.series) == ("carrier", None)
    assert "bus" in data.columns


def test_the_beyond_two_refusal_with_a_facet_does_not_repeat_the_suggestion() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "a", "b"],
            "bus": ["1", "2", "1", "2"],
            "bus_carrier": ["1", "1", "2", "2"],
            "country": ["1", "2", "2", "1"],
            "value": 1.0,
        }
    )
    with pytest.raises(UnprocessableError) as raised:
        assign_encoding(
            *synthetic(frame, groupby=["carrier", "bus", "bus_carrier", "country"]),
            facet="carrier",
        )
    assert "beyond the two" in raised.value.detail
    assert "facet by one of them" not in raised.value.detail


def test_facet_form_table_marks_the_five_cartesian_forms() -> None:
    assert {n for n, r in StatisticsChart.FORMS.items() if r.facets} == {
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
    }
    assert not any(
        r.facets
        for variant in CHART_VARIANTS
        if variant not in (StatisticsChart, CompareChart, TableChart)
        for r in variant.FORMS.values()
    )


@group_of("comparison")
def test_a_metric_note_reaches_the_payload_notes(stats_fixtures: FixtureStore) -> None:
    payload = render(
        stats_fixtures,
        "comparison",
        {"metric": "emissions", "groupby_time": "none"},
    )
    note = (
        "emissions: carrier emission factors \u00d7 generator primary energy, plus "
        "\u00d7 net energy drawn from stores and storage units"
    )
    assert payload["notes"].count(note) == 1
    assert payload["unit"] == "t_co2"


def sector_result(unit: str | None = None) -> StatisticsFrame:
    frame = pd.DataFrame(
        {
            "snapshot": ["t0"] * 4,
            "carrier": ["heat pump", "distribution", "distribution", "boiler"],
            "bus_carrier": ["urban central heat", "AC", "low voltage", "misc"],
            "value": [5.0, -10.0, 9.5, 1.0],
        }
    )
    dims = ("snapshot", "carrier", "bus_carrier")
    return StatisticsFrame(frame=frame, unit=unit, dimensions=dims)


def test_by_sector_nets_within_a_sector_in_sector_order() -> None:
    out = statistics_source.by_sector(sector_result(), "energy_balance")
    assert out.dimensions == ("snapshot", "carrier", "sector")
    rows = list(out.frame[["sector", "carrier", "value"]].itertuples(index=False))
    assert [tuple(r) for r in rows] == [
        ("Power", "distribution", -0.5),
        ("Heat", "heat pump", 5.0),
        ("Other", "boiler", 1.0),
    ]
    assert out.unit == "MWh"
    assert statistics_source.MIXED_NOTE in out.notes
    kept = statistics_source.by_sector(sector_result("MWh_el"), "energy_balance")
    assert kept.unit == "MWh_el"
    assert kept.notes == ()
    unfiltered = statistics_source.by_sector(
        sector_result(), "energy_balance", filtered=False
    )
    assert (unfiltered.unit, unfiltered.notes) == (None, ())


def test_by_sector_keeps_a_netted_zero_without_drop_zero() -> None:
    result = sector_result()
    result.frame.loc[2, "value"] = 10.0  # AC -10 and low voltage +10 net to 0
    kept = statistics_source.by_sector(result, "energy_balance", drop_zero=False)
    assert "Power" in set(kept.frame["sector"])
    dropped = statistics_source.by_sector(result, "energy_balance")
    assert "Power" not in set(dropped.frame["sector"])


def test_by_sector_needs_bus_carrier_and_an_additive_metric() -> None:
    result = sector_result()
    bare = StatisticsFrame(
        frame=result.frame.drop(columns=["bus_carrier"]),
        unit=None,
        dimensions=("snapshot", "carrier"),
    )
    with pytest.raises(UnprocessableError, match="add bus_carrier to groupby"):
        statistics_source.by_sector(bare, "energy_balance")
    with pytest.raises(UnprocessableError, match="summed within a sector"):
        statistics_source.by_sector(result, "capacity_factor")


@pytest.mark.parametrize(
    ("unit", "mode", "x", "expected"),
    [
        ("MWh", "none", "snapshot", "MW"),
        ("MWh", "mean", "snapshot", "MW"),
        ("MWh_el", "none", "snapshot", "MW_el"),
        ("GWh", "mean", "snapshot", "GW"),
        ("MWh", "sum", "snapshot", "MWh"),
        ("MWh", None, "snapshot", "MWh"),
        ("MWh", "none", "carrier", "MWh"),
        ("EUR/MWh", "mean", "snapshot", "EUR/MWh"),
        (None, "none", "snapshot", None),
    ],
)
def test_power_unit(
    unit: str | None, mode: str | None, x: str, expected: str | None
) -> None:
    params = StatisticsParams(metric="energy_balance", groupby_time=mode)
    enc = Encoding(x=x, time=x == "snapshot")
    assert statistics_source.power_unit(unit, params, enc) == expected


def test_an_area_over_too_many_snapshots_is_refused() -> None:
    enc = Encoding(x="snapshot", series="carrier", time=True)
    frame = pd.DataFrame({"snapshot": range(1001), "value": 1.0})
    with pytest.raises(UnprocessableError, match='step of "D" or "W"'):
        statistics_source.check_area_points("area", frame, enc)
    statistics_source.check_area_points("line", frame, enc)
    statistics_source.check_area_points("area", frame.iloc[:1000], enc)


@group_of("model_energy")
def test_sector_facet_renders_own_axes(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("model_energy")
    payload = render_payload(
        "statistics",
        {
            "metric": "energy_balance",
            "groupby": ["carrier", "bus_carrier"],
            "groupby_time": "mean",
            "step": "W",
        },
        f.records,
        f.networks,
        "area",
        facet="sector",
        fold=MAX_SERIES - 1,
    ).model_dump()
    enc = payload["data"]["encoding"]
    assert (enc["facet"], enc["facet_axes"], enc["series"]) == (
        "sector",
        "own",
        "carrier",
    )
    # unfiltered, the buses' unit is unknown, so none is guessed
    assert payload["unit"] is None
    assert set(column(payload, "sector")) == {"Power", "Hydrogen"}


def test_emissions_arrange_sources_then_removals_with_pools() -> None:
    values = {
        "gas": 100.0,
        "coal": 300.0,
        "oil": 3.0,
        "lignite": 2.0,
        "peat": 0.1,
        "DAC": -50.0,
        "biomass CC": -80.0,
        "noise": 1e-12,
    }
    bars, notes = statistics_source.arrange_emissions(values, "t_co2")
    assert bars == [
        ("coal", 300.0),
        ("gas", 100.0),
        ("other sources", 5.1),
        ("biomass CC", -80.0),
        ("DAC", -50.0),
    ]
    assert notes[0].startswith("net ")
    assert "emitted" in notes[0]
    assert "removed" in notes[0]
    assert any(
        "3 sources under 1% of the gross pooled as other sources" in n for n in notes
    )


def test_emissions_without_removals_note_the_total() -> None:
    bars, notes = statistics_source.arrange_emissions({"gas": 10.0}, "t_co2")
    assert bars == [("gas", 10.0)]
    assert notes == ["10 t CO₂ emitted in total"]
    assert statistics_source.arrange_emissions({"gas": 0.0}, "t_co2") == ([], [])


@group_of("ac_dc_meshed")
def test_emissions_chart_carries_its_order(stats_fixtures: FixtureStore) -> None:
    payload = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        "bar",
        {"metric": "emissions", "groupby": ["carrier"]},
    )
    enc = payload["data"]["encoding"]
    assert enc["x"] == "carrier"
    assert enc["x_order"] == column(payload, "carrier")
    values = column(payload, "value")
    signs = [v > 0 for v in values]
    assert signs == sorted(signs, reverse=True)
    assert any("emitted" in n for n in payload["notes"])


@pytest.mark.parametrize(
    ("network", "form", "query"),
    [
        pytest.param(
            "network-solved.nc",
            "area",
            {
                "metric": "energy_balance",
                "groupby": ["carrier"],
                "groupby_time": "none",
            },
            id="balance",
        ),
        # The solve stamps the lines with AC, so only the unsolved file has bare ones.
        pytest.param(
            "network.nc",
            "bar",
            {"metric": "installed_capacity", "groupby": ["carrier"]},
            id="capacity",
        ),
    ],
)
def test_components_without_a_carrier_are_named_unassigned(
    tmp_path: Path, network: str, form: str, query: dict[str, Any]
) -> None:
    record = tmp_path / "net.record"
    write_network_record(pypsa.Network(E2E_FIXTURES / network), record)
    payload = render_payload("statistics", query, [record], ["n"], form)
    carriers = column(payload.model_dump(), "carrier")
    assert set(carriers) == {"gas", "wind", "unassigned"}


STORAGE: dict[str, Any] = {"metric": "optimal_capacity", "storage": True}
NO_CO2_LIMIT = "co2 has no limit and is left out"


def render_stores(
    records: dict[str, Path], form: str = "bar", **query: Any
) -> dict[str, Any]:
    query = {**STORAGE, **query}
    return render_payload(
        "statistics", query, list(records.values()), list(records), form
    ).model_dump()


@pytest.fixture(scope="module")
def unlimited_record(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("unlimited") / "record"
    return stores_record(path, co2=float("inf"), gas=500.0, H2=50.0)


@pytest.fixture(scope="module")
def limited_record(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("limited") / "record"
    return stores_record(path, co2=7.0, gas=500.0, H2=50.0)


def test_an_unlimited_store_leaves_the_others_their_values(
    unlimited_record: Path,
) -> None:
    spec = render_stores({"a": unlimited_record}, groupby=["carrier"])
    shown = dict(zip(column(spec, "carrier"), column(spec, "value"), strict=True))
    assert shown == {"gas": 500.0, "H2": 50.0}
    assert spec["notes"].count(NO_CO2_LIMIT) == 1


@pytest.mark.parametrize("drop_zero", [True, False])
def test_a_country_keeps_the_finite_part_of_its_storage(
    unlimited_record: Path, *, drop_zero: bool
) -> None:
    spec = render_stores(
        {"a": unlimited_record}, groupby=["country"], drop_zero=drop_zero
    )
    assert spec["data"]["columns"] == ["country", "value"]
    assert spec["data"]["rows"] == [["DE", 550.0]]
    assert spec["unit"] == "MWh"
    assert NO_CO2_LIMIT in spec["notes"]


def test_a_country_keeps_the_limited_stores_of_an_unlimited_carrier(
    tmp_path: Path,
) -> None:
    record = stores_record(tmp_path / "a", gas=[float("inf"), 500.0], H2=50.0)
    spec = render_stores({"a": record}, groupby=["country"])
    assert spec["data"]["rows"] == [["DE", 550.0]]
    assert [n for n in spec["notes"] if "limit" in n] == [
        "part of gas has no limit and is left out"
    ]


def test_a_carrier_drawn_in_one_group_is_noted_as_left_out_in_part(
    tmp_path: Path,
) -> None:
    record = stores_record(tmp_path / "a", gas=[float("inf"), 500.0])
    spec = render_stores({"a": record}, groupby=["name", "carrier"])
    assert column(spec, "value") == [500.0]
    assert [n for n in spec["notes"] if "limit" in n] == [
        "part of gas has no limit and is left out"
    ]


def test_a_group_of_only_an_unlimited_store_is_left_out(
    unlimited_record: Path,
) -> None:
    spec = render_stores({"a": unlimited_record}, groupby=["bus_carrier"])
    assert dict(spec["data"]["rows"]) == {"gas": 500.0, "H2": 50.0}
    assert NO_CO2_LIMIT in spec["notes"]


def test_ungrouped_assets_are_noted_by_name(unlimited_record: Path) -> None:
    spec = render_stores({"a": unlimited_record}, groupby=False)
    assert set(column(spec, "name")) == {"gas", "H2"}
    assert NO_CO2_LIMIT in spec["notes"]


def test_only_an_unlimited_store_is_refused_by_name(unlimited_record: Path) -> None:
    with pytest.raises(
        UnprocessableError, match=r"^co2 has no limit; there is nothing else to draw$"
    ):
        render_stores(
            {"a": unlimited_record}, groupby=["carrier"], filters={"carrier": "co2"}
        )


def test_a_store_unlimited_in_one_network_is_noted_with_it(
    unlimited_record: Path, limited_record: Path
) -> None:
    spec = render_stores(
        {"a": unlimited_record, "b": limited_record}, groupby=["carrier"]
    )
    rows = {(n, c): v for n, c, v in spec["data"]["rows"]}
    assert rows == {
        ("a", "gas"): 500.0,
        ("a", "H2"): 50.0,
        ("b", "co2"): 7.0,
        ("b", "gas"): 500.0,
        ("b", "H2"): 50.0,
    }
    assert [n for n in spec["notes"] if "limit" in n] == [f"a: {NO_CO2_LIMIT}"]


def test_the_capacity_mix_keeps_values_beside_an_unlimited_store(
    unlimited_record: Path,
) -> None:
    built = recipe("capacity-mix").build(NetworkSet(("a", "b")))
    bound = bound_over("records", {"a": unlimited_record, "b": unlimited_record})
    payload = render_definition(built, bound).model_dump()
    rows = {(n, c): v for n, c, v in payload["data"]["rows"]}
    assert {c for _, c in rows} == {"oil", "gas", "H2"}
    assert all(v > 0 for v in rows.values())
    assert [n for n in payload["notes"] if "limit" in n] == [NO_CO2_LIMIT]
