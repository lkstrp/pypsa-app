"""The quantity vocabulary, the recipe files, and the pypsa-eur recipes run on a
synthetic solved file laid out as PyPSA writes one (no real network in CI)."""

import csv
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import xarray as xr
import yaml
from pydantic import ValidationError

from knowledge import KnowledgeError, Registry
from knowledge.quantities import (
    PREFIX,
    Quantity,
    QuantityFile,
    Recipe,
    extraction_script,
)
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge, real_knowledge


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    return root


# --- the vocabulary ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("columns", "match"),
    [
        (["value", "carrier"], "last column is 'value'"),
        (["run", "value"], "repeat or reuse"),
        (["a", "a", "value"], "repeat or reuse"),
    ],
)
def test_a_quantity_table_ends_in_value_and_reuses_no_column(
    columns: list[str], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        Quantity(id="q", title="Q", unit="MW", columns=columns)


def test_quantity_ids_are_unique() -> None:
    q = {"id": "q", "title": "Q", "unit": "MW", "columns": ["value"]}
    with pytest.raises(ValidationError, match="quantity ids repeat"):
        QuantityFile(quantities=[q, q])


def test_the_handle_reads_the_vocabulary_and_the_models_recipes() -> None:
    handle = fixture_knowledge()

    assert [q.id for q in handle.quantities()] == ["system-cost", "wind-share"]
    quantity, recipe = handle.quantity("system-cost")
    assert quantity.columns == ["component", "cost", "value"]
    assert recipe is not None
    assert recipe.caveats == ["Fixture only."]
    assert handle.quantity("wind-share")[1] is None
    assert '"""The fixture driver."""' in handle.driver()


def test_without_a_model_quantities_have_no_recipe_and_no_driver() -> None:
    handle = fixture_knowledge(None)

    assert handle.quantity("system-cost")[1] is None
    assert handle.recipes() == []
    with pytest.raises(KnowledgeError, match="No model has no quantity recipes"):
        handle.driver()


def test_an_unknown_quantity_raises_naming_the_ones_there_are() -> None:
    with pytest.raises(KnowledgeError, match=r"No quantity 'nope'.* has .*system-cost"):
        fixture_knowledge().quantity("nope")


def test_a_recipe_outside_the_vocabulary_raises(tree: Path) -> None:
    path = tree / "models" / "alpha" / "quantities.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["recipes"].append({"id": "missing-one", "how": "h"})
    path.write_text(yaml.safe_dump(doc))

    with pytest.raises(KnowledgeError, match="'missing-one'"):
        Registry.open(tree).knowledge("alpha").recipes()


def test_the_script_joins_driver_columns_and_recipes() -> None:
    handle = fixture_knowledge()

    script = extraction_script(handle.driver(), handle.recipes(), handle.quantities())

    ns: dict[str, Any] = {}
    exec(compile(script, "extract_quantities.py", "exec"), ns)
    assert ns["COLUMNS"] == {"system-cost": ["component", "cost", "value"]}
    assert ns["system_cost"](None, {})[0]["value"] == 1.0


def test_the_script_needs_every_required_recipe() -> None:
    recipe = Recipe(id="a", how="h", requires=["b"])

    with pytest.raises(ValueError, match="need b"):
        extraction_script("", [recipe], [])


# --- the pypsa-eur recipes on a synthetic solved file -------------------------------

STEPS = 4
HOURS = 3.0


def _solved() -> xr.Dataset:
    """Two regions, a solar plant that never runs (so its column is left out of the
    sparse series), a gas plant, two loads, an electrolyser and an unbounded link."""
    t = ("snapshots",)

    def ts(component: str, attr: str, rows: list[list[float]]) -> dict[str, Any]:
        var = f"{component}_t_{attr}"
        return {var: (("snapshots", f"{var}_i"), np.array(rows, dtype=float).T)}

    data = {
        "snapshots_snapshot": (
            t,
            np.array(
                ["2013-01-01T00", "2013-01-01T03", "2013-01-01T06", "2013-01-01T09"],
                dtype="datetime64[ns]",
            ),
        ),
        "snapshots_objective": (t, np.full(STEPS, HOURS)),
        "snapshots_generators": (t, np.full(STEPS, HOURS)),
        "buses_carrier": (("buses_i",), ["AC", "H2", "AC"]),
        "buses_country": (("buses_i",), ["DE", "", "FR"]),
        **ts("buses", "marginal_price", [[10, 20, 30, 40], [50, 50, 50, 50]]),
        "generators_bus": (("generators_i",), ["DE0 0", "FR0 0"]),
        "generators_carrier": (("generators_i",), ["solar", "gas"]),
        "generators_p_nom_opt": (("generators_i",), [100.0, 50.0]),
        "generators_capital_cost": (("generators_i",), [10.0, 0.0]),
        "generators_marginal_cost": (("generators_i",), [0.0, 40.0]),
        **ts("generators", "p", [[12, 12, 12, 12]]),
        "loads_bus": (("loads_i",), ["DE0 0", "FR0 0"]),
        "loads_carrier": (("loads_i",), ["electricity", "electricity"]),
        **ts("loads", "p", [[5, 5, 5, 5], [5, 5, 5, 5]]),
        "links_bus0": (("links_i",), ["DE0 0", "DE0 0 H2"]),
        "links_bus1": (("links_i",), ["DE0 0 H2", ""]),
        "links_carrier": (("links_i",), ["H2 Electrolysis", "co2 sequestered"]),
        "links_p_nom_opt": (("links_i",), [20.0, np.inf]),
        "links_capital_cost": (("links_i",), [2.0, 0.0]),
        **ts("links", "p0", [[2, 2, 2, 2]]),
        **ts("links", "p1", [[-1.4, -1.4, -1.4, -1.4]]),
        "stores_bus": (("stores_i",), ["DE0 0 H2"]),
        "stores_carrier": (("stores_i",), ["H2 Store"]),
        "stores_e_nom_opt": (("stores_i",), [1000.0]),
        **ts("stores", "p", [[-1.4, -1.4, -1.4, -1.4]]),
    }
    coords = {
        "snapshots": np.arange(STEPS),
        "buses_i": ["DE0 0", "DE0 0 H2", "FR0 0"],
        "buses_t_marginal_price_i": ["DE0 0", "FR0 0"],
        "generators_i": ["DE0 0 solar", "FR0 0 gas"],
        "generators_t_p_i": ["FR0 0 gas"],
        "loads_i": ["DE0 0", "FR0 0"],
        "loads_t_p_i": ["DE0 0", "FR0 0"],
        "links_i": ["DE0 0 electrolysis", "co2 sequestered"],
        "links_t_p0_i": ["DE0 0 electrolysis"],
        "links_t_p1_i": ["DE0 0 electrolysis"],
        "stores_i": ["DE0 0 H2 store"],
        "stores_t_p_i": ["DE0 0 H2 store"],
    }
    return xr.Dataset(data, coords=coords)


def _real_script() -> str:
    handle = real_knowledge("pypsa-eur")
    return extraction_script(handle.driver(), handle.recipes(), handle.quantities())


@pytest.fixture(scope="module")
def recipes() -> dict[str, Any]:
    ns: dict[str, Any] = {"__name__": "extract_quantities"}
    exec(compile(_real_script(), "extract_quantities.py", "exec"), ns)
    return ns


def test_optimal_capacity_sums_by_component_and_carrier_without_unbounded(
    recipes: dict[str, Any],
) -> None:
    assert recipes["optimal_capacity"](_solved(), {}) == [
        {"component": "generators", "carrier": "gas", "value": 50.0},
        {"component": "generators", "carrier": "solar", "value": 100.0},
        {"component": "links", "carrier": "H2 Electrolysis", "value": 20.0},
    ]


def test_system_cost_splits_capex_and_weighted_opex(recipes: dict[str, Any]) -> None:
    rows = recipes["system_cost"](_solved(), {})

    assert rows == [
        {
            "component": "generators",
            "carrier": "gas",
            "cost": "opex",
            "value": HOURS * 40 * 12 * STEPS,
        },
        {
            "component": "generators",
            "carrier": "solar",
            "cost": "capex",
            "value": 1000.0,
        },
        {
            "component": "links",
            "carrier": "H2 Electrolysis",
            "cost": "capex",
            "value": 40.0,
        },
    ]


def test_energy_balance_closes_at_each_bus_carrier(recipes: dict[str, Any]) -> None:
    rows = recipes["energy_balance"](_solved(), {})

    found = {(r["component"], r["carrier"], r["bus_carrier"]): r["value"] for r in rows}
    hours = HOURS * STEPS
    assert found == pytest.approx(
        {
            ("generators", "gas", "AC"): 12 * hours,
            ("loads", "electricity", "AC"): -10 * hours,
            ("links", "H2 Electrolysis", "AC"): -2 * hours,
            ("links", "H2 Electrolysis", "H2"): 1.4 * hours,
            ("stores", "H2 Store", "H2"): -1.4 * hours,
        }
    )
    for carrier in ("AC", "H2"):
        assert sum(
            r["value"] for r in rows if r["bus_carrier"] == carrier
        ) == pytest.approx(0)


def test_electricity_price_is_the_time_weighted_mean_per_ac_bus(
    recipes: dict[str, Any],
) -> None:
    assert recipes["electricity_price"](_solved(), {}) == [
        {"bus": "DE0 0", "country": "DE", "value": 25.0},
        {"bus": "FR0 0", "country": "FR", "value": 50.0},
    ]


def test_a_bus_without_a_country_takes_its_location_or_name(
    recipes: dict[str, Any],
) -> None:
    assert recipes["country_of"](_solved())["DE0 0 H2"] == "DE"


def test_the_driver_writes_one_table_per_quantity_and_replaces_on_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    networks = tmp_path / "results" / "syn-run" / "networks"
    networks.mkdir(parents=True)
    _solved().to_netcdf(networks / "solved_2030.nc")
    script = tmp_path / "analysis" / "extract_quantities.py"
    script.parent.mkdir()
    script.write_text(_real_script())
    monkeypatch.chdir(tmp_path)
    argv = [
        "extract_quantities.py",
        "--files",
        "results/*/networks/solved_*.nc",
        "--quantities",
        "electricity-price,system-cost",
    ]
    monkeypatch.setattr(sys, "argv", argv)

    for _ in range(2):
        ns: dict[str, Any] = {"__name__": "extract_quantities"}
        exec(compile(script.read_text(), str(script), "exec"), ns)
        assert ns["main"]() == 0

    with (tmp_path / "analysis" / "quantities" / "electricity-price.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0]) == [*PREFIX, "bus", "country", "value"]
    assert [(r["run"], r["weather_year"], r["horizon"], r["bus"]) for r in rows] == [
        ("syn-run", "2013", "2030", "DE0 0"),
        ("syn-run", "2013", "2030", "FR0 0"),
    ]
    assert (tmp_path / "analysis" / "quantities" / "system-cost.csv").is_file()
    out = capsys.readouterr().out
    assert "electricity-price 2 rows" in out
    assert "[" not in out


def test_the_driver_refuses_a_quantity_it_has_no_recipe_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ns: dict[str, Any] = {"__name__": "extract_quantities"}
    exec(compile(_real_script(), "extract_quantities.py", "exec"), ns)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", "--files", "f.nc", "--quantities", "nope"])

    with pytest.raises(SystemExit):
        ns["main"]()


# --- the site quantities: prices where one site sits ----------------------------------


def _site_file(*, capped: bool = True, gas: bool = True) -> xr.Dataset:
    """Two German regions and a French one; gas is priced at the western German one."""
    t = ("snapshots",)
    buses = ["DE0 0", "DE0 1", "FR0 0", *(["DE0 1 gas"] if gas else [])]
    prices = [[10, 20, 30, 40], [20, 40, 60, 80], [50, 50, 50, 50]]
    data: dict[str, Any] = {
        "snapshots_snapshot": (
            t,
            np.array(
                ["2013-01-01T00", "2013-01-01T03", "2013-01-01T06", "2013-01-01T09"],
                dtype="datetime64[ns]",
            ),
        ),
        "snapshots_objective": (t, np.full(STEPS, HOURS)),
        "buses_carrier": (("buses_i",), ["AC", "AC", "AC", *(["gas"] if gas else [])]),
        "buses_country": (("buses_i",), ["DE", "DE", "FR", *([""] if gas else [])]),
        "buses_location": (("buses_i",), ["", "", "", *(["DE0 1"] if gas else [])]),
        "buses_x": (("buses_i",), [13.4, 7.0, 2.3, *([7.0] if gas else [])]),
        "buses_y": (("buses_i",), [52.5, 51.4, 48.9, *([51.4] if gas else [])]),
        "buses_t_marginal_price": (
            ("snapshots", "buses_t_marginal_price_i"),
            np.array([*prices, *([[30.0, 30.1, 30.0, 30.1]] if gas else [])]).T,
        ),
    }
    coords: dict[str, Any] = {
        "snapshots": np.arange(STEPS),
        "buses_i": buses,
        "buses_t_marginal_price_i": buses,
    }
    if capped:
        data["global_constraints_mu"] = (("global_constraints_i",), [3.0, -85.0])
        coords["global_constraints_i"] = ["lv_limit", "CO2Limit-2030"]
    return xr.Dataset(data, coords=coords)


ESSEN = {"site": "7.01,51.45,de"}


def test_the_site_price_is_that_of_the_nearest_bus_of_its_country_step_by_step(
    recipes: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    rows = recipes["site_electricity_price"](_site_file(), ESSEN)

    assert rows == [
        {"step": step, "hours": HOURS, "value": value}
        for step, value in enumerate([20.0, 40.0, 60.0, 80.0])
    ]
    with (tmp_path / "analysis/quantities/site-electricity-price.meta.csv").open() as f:
        (meta,) = csv.DictReader(f)
    assert (meta["buses"], meta["mean"], meta["min"], meta["max"]) == (
        "DE0 1",
        "50.0",
        "20.0",
        "80.0",
    )
    assert float(meta["bus_distance_km"]) < 10
    assert float(meta["zone_mean"]) == pytest.approx(37.5)


def test_the_site_price_can_average_the_nearest_buses(
    recipes: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    rows = recipes["site_electricity_price"](_site_file(), {"site": "7.01,51.45,DE,2"})

    assert [row["value"] for row in rows] == [15.0, 30.0, 45.0, 60.0]


@pytest.mark.parametrize(
    ("site", "match"),
    [("", "pass --arg site=lon,lat,country"), ("7,51,PL", "no priced electricity bus")],
)
def test_a_site_that_cannot_be_placed_stops_the_extraction(
    recipes: dict[str, Any], site: str, match: str
) -> None:
    with pytest.raises(SystemExit, match=match):
        recipes["site_electricity_price"](_site_file(), {"site": site})


def test_the_gas_price_is_one_value_at_the_site_s_region(
    recipes: dict[str, Any],
) -> None:
    assert recipes["gas_price"](_site_file(), ESSEN) == [{"value": 30.05}]
    # no gas bus where the site is: no row, never another region's price
    assert recipes["gas_price"](_site_file(), {"site": "13.4,52.5,DE"}) == []
    assert recipes["gas_price"](_site_file(gas=False), ESSEN) == []


def test_a_gas_price_that_moves_through_the_year_is_refused(
    recipes: dict[str, Any],
) -> None:
    ds = _site_file()
    prices = ds["buses_t_marginal_price"].values.copy()
    prices[0, 3] = 45.0
    ds["buses_t_marginal_price"] = (ds["buses_t_marginal_price"].dims, prices)

    with pytest.raises(SystemExit, match="it is not one fuel price"):
        recipes["gas_price"](ds, ESSEN)


def test_the_carbon_price_is_the_cap_s_shadow_price_else_the_configured_one(
    recipes: dict[str, Any], tmp_path: Path
) -> None:
    assert recipes["carbon_price"](_site_file(), {}) == [{"value": 85.0}]

    networks = tmp_path / "results" / "syn-run" / "networks"
    networks.mkdir(parents=True)
    _site_file(capped=False).to_netcdf(networks / "solved_2030.nc")
    with xr.open_dataset(networks / "solved_2030.nc") as ds:
        assert recipes["carbon_price"](ds, {}) == []
        (networks.parent / "config.yaml").write_text(
            "costs:\n  emission_prices:\n    co2:\n      2030: 120\n      2040: 200\n"
        )
        assert recipes["carbon_price"](ds, {}) == [{"value": 120.0}]
