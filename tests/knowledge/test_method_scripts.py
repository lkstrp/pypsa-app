"""The method scripts shipped beside their cards, checked against their source.

`investor_appraisal.py` is a port of the price-taker study page's `model.js`. Every
expected number here was printed by that model under node, with the plan's synthetic
prices (always) and with the real price series of the reference pathway (a local
check: the price files are not in the repository).
"""

import csv
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from tests.support.knowledge import real_knowledge
from tests.support.scripts import load_script

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "src/knowledge/base/general/methods/investor_appraisal.py"
appraisal = load_script(SCRIPT)

# Real prices: prices/sector_wy2013_<year>.json of the price-taker study, beside the
# checkout unless APPRAISAL_PRICES names the folder.
REAL_PRICES = Path(
    os.environ.get("APPRAISAL_PRICES")
    or REPO_ROOT.parent / "runs" / "price-taker-nrw" / "prices"
)
REAL_YEARS = (2025, 2030, 2035, 2040, 2045, 2050)
RUN = "eu-sector-myopic"

# Three model years of eight steps of 1,095 hours: electricity, gas, carbon.
SYNTHETIC: dict[int, tuple[list[float], float, float]] = {
    2030: ([20, 40, 60, 80, 100, 120, 60, 40], 28.4, 85),
    2040: ([0, 30, 60, 90, 150, 400, 80, 50], 25.6, 300),
    2045: ([10, 20, 50, 70, 110, 250, 90, 30], 24.2, 250),
}
STEP_HOURS = 1095.0
# per model year: electricity per step, gas, carbon (None: the table has no row)
Years = Mapping[int, tuple[list[float], float | None, float | None]]

RATE = 1e-5
YEARS = 0.002


def money(value: float) -> Any:
    """Within one euro or a millionth, whichever is wider."""
    return pytest.approx(value, rel=1e-6, abs=1)


def year_prices(el: list[float], gas: float, co2: float) -> Any:
    return appraisal.YearPrices(
        el=np.asarray(el, dtype=float),
        hours=np.full(len(el), 8760 / len(el)),
        gas=gas,
        co2=co2,
    )


def synthetic() -> dict[int, Any]:
    return {year: year_prices(*prices) for year, prices in SYNTHETIC.items()}


def write_tables(
    folder: Path,
    runs: Mapping[tuple[str, int], Years],
    *,
    step_hours: float | None = None,
) -> Path:
    """Quantity tables as the extraction writes them: one row per step or value."""
    folder.mkdir(parents=True, exist_ok=True)
    rows: dict[str, list[tuple[Any, ...]]] = {q: [] for q in appraisal.QUANTITIES}
    for (run, weather), years in runs.items():
        for year, (el, gas, co2) in years.items():
            hours = step_hours or 8760 / len(el)
            rows["site-electricity-price"] += [
                (run, weather, year, step, hours, value)
                for step, value in enumerate(el)
            ]
            if gas is not None:
                rows["gas-price"].append((run, weather, year, gas))
            if co2 is not None:
                rows["carbon-price"].append((run, weather, year, co2))
    for quantity, lines in rows.items():
        with (folder / f"{quantity}.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow((*appraisal.PREFIX, *appraisal.COLUMNS[quantity]))
            writer.writerows(lines)
    return folder


def read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def case(**over: float | str) -> Any:
    return appraisal.apply_case(appraisal.defaults(), over)


# --- what the script declares -----------------------------------------------------


def test_the_script_declares_its_inputs_quantities_and_outputs() -> None:
    assert appraisal.QUANTITIES == (
        "site-electricity-price",
        "gas-price",
        "carbon-price",
    )
    assert set(appraisal.OUTPUTS) == {
        "summary.csv",
        "verdict.csv",
        "cash_flow.csv",
        "steam_cost.csv",
        "options.csv",
        "sensitivity.csv",
        "price_outlook.csv",
        "carbon_price.csv",
        "runs_used.csv",
        "not_shown.csv",
    }
    assert appraisal.OUTPUTS["verdict.csv"] == ("metric", "value", "unit", "note")
    for columns in appraisal.OUTPUTS.values():
        assert len(set(columns)) == len(columns)
    assert all(isinstance(text, str) and text for text in appraisal.INPUTS.values())


def test_every_question_of_the_site_investment_topic_is_a_named_input() -> None:
    topic, _ = real_knowledge("pypsa-eur").topic("site-investment")

    assert topic.analysis == "investor-appraisal"
    assert {item.key for item in topic.user_inputs} == set(appraisal.INPUTS)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("site.boiler_eff", 90),
        ("fin.wacc", 6),
        ("fin.tax", 30),
        ("fin.debt_share", 60),
        ("support.grant", 30),
    ],
)
def test_a_percentage_given_for_a_share_is_refused(key: str, value: float) -> None:
    with pytest.raises(ValueError, match=rf"{key} is {value}: give it as a share"):
        appraisal.merge_inputs(appraisal.defaults(), {key: value})


def test_the_defaults_are_those_of_the_page_and_survive_json() -> None:
    p = appraisal.defaults()

    assert p["site"]["heat_mw"] == 40
    assert p["tech"]["hp_cop"] == 2.3
    assert p["el"]["band"] == [[8000, 0.10], [7500, 0.15], [7000, 0.20]]
    assert p["fin"]["wacc"] == 0.06
    assert appraisal.build_year(p) == 2027
    # constants of the page that became inputs
    assert p["gas"]["network_base_year"] == 2026
    assert p["el"]["band_min_energy_mwh"] == 10000
    assert p["eb_margins"] == [0, 5, 10, 20, 35, 60, 100, None]
    assert p["prices"]["hold_last_years"] == 4
    assert p["unit_cost_years"] == [2028, 2030, 2035, 2040]
    assert json.loads(json.dumps(p)) == p


# --- inputs.json ------------------------------------------------------------------


def test_inputs_override_nested_or_dotted_and_missing_keys_keep_the_default() -> None:
    p = appraisal.merge_inputs(
        appraisal.defaults(),
        {
            "site": {"heat_mw": 45},
            "tech.hp_cop": 3.0,
            "options.hp_base.hp": 25,
            "el": {"band_end": None},
        },
    )

    assert p["site"]["heat_mw"] == 45
    assert p["site"]["boiler_eff"] == 0.90
    assert p["tech"]["hp_cop"] == 3.0
    assert p["options"]["hp_base"] == {
        "label": "Heat pump, running around the clock",
        "hp": 25,
        "eb": 0,
        "hp_mode": "must",
    }
    assert p["el"]["band_end"] is None
    assert appraisal.defaults()["site"]["heat_mw"] == 40


def test_an_option_of_ones_own_can_be_added_and_chosen() -> None:
    p = appraisal.merge_inputs(
        appraisal.defaults(),
        {"options": {"hp_small": {"hp": 10, "hp_mode": "must"}}, "option": "hp_small"},
    )

    assert p["options"]["hp_small"] == {
        "label": "hp_small",
        "hp": 10,
        "eb": 0,
        "hp_mode": "must",
    }
    assert appraisal.capex(p, "hp_small").plant == 10 * 1000 * 1950


@pytest.mark.parametrize(
    ("overrides", "error", "match"),
    [
        ({"site": {"heat": 45}}, ValueError, r"unknown key site\.heat; .*heat_mw"),
        ({"plant.heat_mw": 45}, ValueError, r"unknown key plant\.heat_mw"),
        ({"tech": {"hp_cop": "2.3"}}, TypeError, r"tech\.hp_cop must be a number"),
        ({"fin.wacc": None}, TypeError, r"fin\.wacc must be a number"),
        ({"carbon.mode": "forecast"}, ValueError, r"carbon\.mode is 'forecast'"),
        ({"option": "gas"}, ValueError, "option is 'gas', not one of hp_base"),
    ],
)
def test_a_key_the_script_does_not_know_or_cannot_read_is_refused(
    overrides: dict[str, Any], error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        appraisal.merge_inputs(appraisal.defaults(), overrides)


# --- delivered prices -------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "price"), [(2025, 90), (2028, 95), (2035, 140), (2045, 180)]
)
def test_the_market_carbon_path_is_linear_between_its_points_and_flat_outside(
    year: int, price: float
) -> None:
    run_value = year_prices([50.0], 30.0, 400.0)

    assert appraisal.carbon_price(run_value, case(carbon="market"), year) == price
    assert appraisal.carbon_price(run_value, case(carbon="model"), year) == 400
    assert appraisal.carbon_price(run_value, case(carbon=150), year) == 150


def test_the_capital_charge_spreads_a_euro_after_tax_over_the_life() -> None:
    charge = appraisal.capital_charge(appraisal.defaults())

    assert charge == pytest.approx(0.097049, abs=1e-6)


# --- one year of operation, synthetic prices --------------------------------------


def test_the_reference_burns_gas_for_all_the_steam() -> None:
    series, p = synthetic(), appraisal.defaults()

    year = appraisal.operate(series[2030], 2030, p, "gas")

    assert year.total == money(21_705_102.05)
    assert year.gas_heat == pytest.approx(40 * 8760)
    assert year.cost["el_network"] == 0
    assert year.peak == 0


def test_a_must_run_heat_pump_lifts_the_site_into_a_better_discount_tier() -> None:
    series, p = synthetic(), appraisal.defaults()

    year = appraisal.operate(series[2030], 2030, p, "hp_base")

    assert year.total == money(17_116_231.09)
    assert year.peak == pytest.approx(8.3478, abs=5e-5)
    assert (year.band_base, year.band_with) == (0.15, 0.10)
    assert year.hp_heat + year.eb_heat + year.gas_heat == pytest.approx(year.heat)


def test_the_electrode_boiler_is_held_back_by_the_margin_that_costs_least() -> None:
    series, p = synthetic(), appraisal.defaults()

    year = appraisal.operate(series[2030], 2031, p, "hybrid")

    assert year.total == money(17_183_020.50)
    assert year.eb_margin == 35
    worse = [
        appraisal.operate_at(series[2030], 2031, p, "hybrid", margin).total
        for margin in (0, 5, 10, 20, 60, 100)
    ]
    assert min(worse) >= year.total


@pytest.mark.parametrize(
    ("option", "total", "hp_hours", "eb_hours", "peak"),
    [
        ("hp_flex", 29_543_947.46, 7665, 0, 8.3478),
        ("eb_flex", 36_746_383.03, 0, 6570, 20.202),
        ("hybrid", 27_881_413.16, 7665, 6570, 28.5498),
    ],
)
def test_flexible_units_run_only_in_the_steps_where_they_beat_gas(
    option: str, total: float, hp_hours: float, eb_hours: float, peak: float
) -> None:
    year = appraisal.operate(synthetic()[2040], 2040, appraisal.defaults(), option)

    assert year.total == money(total)
    assert (year.hp_hours, year.eb_hours) == (hp_hours, eb_hours)
    assert year.peak == pytest.approx(peak, abs=5e-4)


def test_step_hours_come_from_the_table_not_from_the_step_count() -> None:
    whole, p = synthetic()[2040], appraisal.defaults()
    # the first step cut into a quarter and three quarters of its hours
    split = appraisal.YearPrices(
        el=np.concatenate(([whole.el[0]], whole.el)),
        hours=np.concatenate(([STEP_HOURS / 4, STEP_HOURS * 3 / 4], whole.hours[1:])),
        gas=whole.gas,
        co2=whole.co2,
    )

    for option in ("gas", "hp_base", "hybrid"):
        cut = appraisal.operate(split, 2040, p, option)
        assert cut.total == money(appraisal.operate(whole, 2040, p, option).total)
    assert appraisal.operate(split, 2040, p, "hp_flex").hp_hours == 7665


# --- the asset's life, synthetic prices -------------------------------------------


def test_years_between_model_years_are_weighted_and_the_last_one_is_held() -> None:
    series = synthetic()

    assert appraisal.bracket(series, 2028, 4) == [(2030, 1.0)]
    assert appraisal.bracket(series, 2032, 4) == [(2030, 0.8), (2040, 0.2)]
    # as the page has it: a model year inside the range keeps its neighbour at zero
    assert appraisal.bracket(series, 2040, 4) == [(2030, 0.0), (2040, 1.0)]
    assert appraisal.bracket(series, 2045, 4) == [(2045, 1.0)]
    assert appraisal.bracket(series, 2049, 4) == [(2045, 1.0)]
    assert appraisal.bracket(series, 2050, 4) is None
    assert appraisal.bracket({}, 2030, 4) is None


def test_results_are_blended_between_model_years_not_prices() -> None:
    series, p = synthetic(), appraisal.defaults()

    year = appraisal.year_result(series, 2032, p, "hp_flex")

    low = appraisal.operate(series[2030], 2032, p, "hp_flex")
    high = appraisal.operate(series[2040], 2032, p, "hp_flex")
    assert year.total == pytest.approx(0.8 * low.total + 0.2 * high.total)
    assert year.cost["gas"] == pytest.approx(
        0.8 * low.cost["gas"] + 0.2 * high.cost["gas"]
    )
    assert year.hp_hours == pytest.approx(0.8 * low.hp_hours + 0.2 * high.hp_hours)
    at_model_year = appraisal.year_result(series, 2040, p, "hybrid")
    assert at_model_year == appraisal.operate(series[2040], 2040, p, "hybrid")


def test_the_base_appraisal_of_the_heat_pump() -> None:
    result = appraisal.appraise(synthetic(), appraisal.defaults(), "hp_base")

    assert result.complete
    assert result.npv == money(23_108_585.51)
    assert result.irr == pytest.approx(0.142491, abs=RATE)
    assert result.payback == pytest.approx(7.1318, abs=YEARS)
    assert result.payback_discounted == pytest.approx(9.2102, abs=YEARS)
    assert result.equity_irr == pytest.approx(0.222163, abs=RATE)
    assert result.min_dscr == pytest.approx(1.6521, abs=YEARS)
    assert result.capex.net == money(27_625_217.39)
    assert len(result.flows) == 21
    assert result.flows[0] == -result.capex.net


@pytest.mark.parametrize(
    ("option", "npv", "irr"),
    [
        ("hp_flex", 27_799_088.31, None),
        ("eb_flex", 3_225_781.59, 0.125720),
        ("hybrid", 30_676_225.67, None),
    ],
)
def test_the_other_options(option: str, npv: float, irr: float | None) -> None:
    result = appraisal.appraise(synthetic(), appraisal.defaults(), option)

    assert result.npv == money(npv)
    if irr is not None:
        assert result.irr == pytest.approx(irr, abs=RATE)


def test_carbon_on_the_market_path_and_the_premium_of_an_auction() -> None:
    series = synthetic()

    market = appraisal.appraise(series, case(carbon="market"), "hp_base")
    auction = appraisal.appraise(series, case(grant="auction"), "hp_base")

    assert market.npv == money(9_444_497.13)
    assert market.irr == pytest.approx(0.104696, abs=RATE)
    assert auction.npv == money(27_015_363.69)
    assert auction.capex.grant == 0
    assert auction.years[0].premium == money(4_416_721.92)
    assert [row.premium > 0 for row in auction.years[:6]] == [True] * 5 + [False]


def test_prices_that_end_too_early_leave_the_appraisal_incomplete() -> None:
    series = synthetic()
    del series[2045]

    result = appraisal.appraise(series, appraisal.defaults(), "hp_base")

    assert not result.complete
    assert len(result.years) == 17
    assert np.isnan(result.npv)
    assert appraisal.verdict(result, 7) == "incomplete"
    rows = appraisal.verdict_rows(result, None, appraisal.defaults())
    assert [row["value"] for row in rows] == [None] * 4
    assert rows[0]["note"] == "prices cover only 17 of the 20 years appraised"


def test_the_verdict_needs_a_positive_value_and_a_payback_within_the_limit() -> None:
    series = synthetic()
    base = appraisal.appraise(series, appraisal.defaults(), "hp_base")
    capped = appraisal.appraise(series, case(carbon=100), "hp_base")

    # worth 23.1 million with a payback of 7.13 years
    assert appraisal.verdict(base, 7) == "marginal"
    assert appraisal.verdict(base, 8) == "yes"
    assert capped.npv == money(-4_716_235.93)
    assert appraisal.verdict(capped, 20) == "no"


def test_the_verdict_table_reports_the_market_view_when_it_is_no_yes() -> None:
    series = synthetic()
    p = appraisal.merge_inputs(appraisal.defaults(), {"fin.hurdle_payback": 7.2})
    base = appraisal.appraise(series, p, "hp_base")
    market = appraisal.appraise(
        series, appraisal.apply_case(p, {"carbon": "market"}), "hp_base"
    )

    rows = appraisal.verdict_rows(base, market, p)

    assert [row["metric"] for row in rows] == [
        "Net present value",
        "Payback",
        "Return",
        "CO2 avoided",
    ]
    assert [row["value"] for row in rows[:3]] == [23.1, 7.1, 14.2]
    assert rows[0]["note"] == (
        "verdict: yes; after tax, at 6.0 % real; with carbon on the market path: "
        "9.4 EUR million, payback 7.5 years"
    )
    assert rows[1]["note"] == "limit 7.2 years; 9.2 years counting the cost of capital"


def test_one_assumption_at_a_time_widest_spread_first() -> None:
    series, p = synthetic(), appraisal.defaults()
    base = appraisal.appraise(series, p, "hp_base")

    rows = appraisal.sensitivity_rows(series, p, base)

    npv = {(row["lever"], row["side"]): row["npv_eur_m"] * 1e6 for row in rows}
    assert npv == {
        ("Heat pump efficiency", "low"): money(5_193_660.33),
        ("Heat pump efficiency", "high"): money(38_157_122.66),
        ("Cost of capital", "low"): money(12_028_462.53),
        ("Cost of capital", "high"): money(33_280_372.58),
        ("Heat pump cost", "low"): money(13_658_696.91),
        ("Heat pump cost", "high"): money(31_446_722.52),
        ("Network discount", "low"): money(19_102_721.25),
        ("Network discount", "high"): money(35_186_578.23),
        ("Carbon price paid", "low"): money(9_444_497.13),
        ("Carbon price paid", "high"): money(23_108_585.51),
        ("Public support", "low"): money(13_991_976.07),
        ("Public support", "high"): money(26_147_455.33),
    }
    assert list(dict.fromkeys(row["lever"] for row in rows)) == [
        "Heat pump efficiency",
        "Cost of capital",
        "Heat pump cost",
        "Network discount",
        "Carbon price paid",
        "Public support",
    ]
    assert all(
        row["delta_eur_m"] == pytest.approx(row["npv_eur_m"] - row["base_npv_eur_m"])
        for row in rows
    )


def test_unit_costs_by_route_at_the_yearly_mean_price() -> None:
    costs = appraisal.route_costs(appraisal.defaults(), synthetic(), [2030, 2035, 2040])

    totals = {
        year: [sum(costs[year][route].values()) for route in ("gas", "hp", "eb")]
        for year in costs
    }
    assert totals[2030] == pytest.approx([61.9438, 52.7215, 78.8921], abs=5e-5)
    assert totals[2035] == pytest.approx([85.6510, 73.1065, 126.2514], abs=5e-5)
    assert totals[2040] == pytest.approx([109.6145, 82.3457, 147.7160], abs=5e-5)
    assert list(costs[2030]["hp"]) == ["capital", "el", "network", "adders", "om"]


# --- the command line -------------------------------------------------------------


def test_the_command_line_writes_every_declared_table(tmp_path: Path) -> None:
    quantities = write_tables(tmp_path / "quantities", {(RUN, 2013): SYNTHETIC})
    inputs = tmp_path / "inputs.json"
    inputs.write_text("{}")
    out = tmp_path / "results"

    done = subprocess.run(
        [
            *(sys.executable, str(SCRIPT)),
            *("--quantities", str(quantities), "--inputs", str(inputs)),
            *("--out", str(out), "--run", RUN),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert sorted(path.name for path in out.iterdir()) == sorted(appraisal.OUTPUTS)
    for name, columns in appraisal.OUTPUTS.items():
        with (out / name).open(newline="") as handle:
            assert tuple(next(csv.reader(handle))) == columns, name
    assert "Net present value: 23.1 EUR million (verdict: marginal" in done.stdout

    summary = read(out / "summary.csv")
    assert [(row["case"], row["option"]) for row in summary] == [
        ("base", "hp_base"),
        ("base", "hp_flex"),
        ("base", "eb_flex"),
        ("base", "hybrid"),
        ("carbon", "hp_base"),
        ("cop", "hp_base"),
        ("wacc", "hp_base"),
    ]
    assert {(row["run"], row["weather_year"]) for row in summary} == {(RUN, "2013")}
    assert float(summary[0]["npv_eur"]) == money(23_108_585.51)
    assert (summary[0]["complete"], summary[0]["verdict"]) == ("true", "marginal")
    assert float(summary[3]["npv_eur"]) == money(30_676_225.67)
    assert float(summary[4]["npv_eur"]) == money(9_444_497.13)
    assert float(summary[6]["npv_eur"]) == money(12_028_462.53)

    assert len(read(out / "verdict.csv")) == 4
    assert [row["option"] for row in read(out / "options.csv")] == [
        "hp_base",
        "hp_flex",
        "eb_flex",
        "hybrid",
    ]
    assert len(read(out / "sensitivity.csv")) == 12
    assert len(read(out / "not_shown.csv")) == 4
    assert [row["status"] for row in read(out / "runs_used.csv")] == ["appraised"] * 3

    cash = [row for row in read(out / "cash_flow.csv") if row["case"] == "base"]
    assert [int(row["year"]) for row in cash] == list(range(2027, 2048))
    # the discounted payback of 9.21 years falls in the tenth year of operation
    assert cash[0]["case_label"] == "Base case: 23.1 EUR million, paid back in 2037"
    assert float(cash[-1]["running_total_eur_m"]) == pytest.approx(23.108586, abs=1e-6)
    assert {row["case"] for row in read(out / "cash_flow.csv")} == {
        "base",
        "carbon",
        "cop",
        "wacc",
    }

    steam = read(out / "steam_cost.csv")
    assert sorted({int(row["year"]) for row in steam}) == [2028, 2030, 2035, 2040]
    assert list(dict.fromkeys(row["route_label"] for row in steam)) == [
        "Gas boiler",
        "Heat pump",
        "Electrode boiler",
        "Heat pump, COP 1.8",
        "Heat pump, COP 3.0",
        "Gas boiler, carbon on the market path",
    ]
    heat_pump = sum(
        float(row["eur_per_mwh"])
        for row in steam
        if (row["year"], row["route"]) == ("2030", "hp")
    )
    assert heat_pump == pytest.approx(52.7215, abs=5e-5)

    outlook = read(out / "price_outlook.csv")
    assert [float(row["electricity_mean"]) for row in outlook] == [65, 107.5, 78.75]
    carbon = read(out / "carbon_price.csv")
    assert [(row["year"], row["view"], float(row["eur_per_t"])) for row in carbon] == [
        ("2030", "Model run", 85),
        ("2030", "Market path", 100),
        ("2040", "Model run", 300),
        ("2040", "Market path", 180),
        ("2045", "Model run", 250),
        ("2045", "Market path", 180),
    ]


def test_inputs_reach_the_tables_and_other_runs_are_compared(tmp_path: Path) -> None:
    other = {year: (el, None, co2) for year, (el, _, co2) in SYNTHETIC.items()}
    lost = {2030: (SYNTHETIC[2030][0], None, None)}
    quantities = write_tables(
        tmp_path / "quantities",
        {(RUN, 2013): SYNTHETIC, ("power", 2013): other, ("lost", 2019): lost},
    )
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"carbon": {"mode": "market"}, "option": "hybrid"}))
    out = tmp_path / "results"
    arguments = ["--quantities", str(quantities), "--inputs", str(inputs)]

    assert appraisal.main([*arguments, "--out", str(out), "--run", RUN]) == 0

    summary = read(out / "summary.csv")
    lead = [row for row in summary if row["case"] == "base" and row["run"] == RUN]
    assert [row["option"] for row in lead][-1] == "hybrid"
    # a run without a gas price takes the one of the same model year
    compared = next(row for row in summary if row["run"] == "power")
    assert compared["option"] == "hybrid"
    assert float(compared["npv_eur"]) == pytest.approx(
        float(next(row for row in lead if row["option"] == "hybrid")["npv_eur"])
    )
    statuses = {
        (r["run"], r["model_year"]): r["status"] for r in read(out / "runs_used.csv")
    }
    assert statuses[RUN, "2030"] == "appraised"
    assert statuses["power", "2040"] == "compared"
    assert statuses["lost", "2030"] == "left out: no carbon-price"
    # the other carbon view is now the model run's
    cash = read(out / "cash_flow.csv")
    assert any(
        row["case_label"].startswith("Carbon as in the model run") for row in cash
    )


def test_without_a_named_run_the_setup_s_own_run_is_appraised(tmp_path: Path) -> None:
    """Weather-year repeats are as long as the setup's own run and sort before it."""
    short = {2030: SYNTHETIC[2030]}
    quantities = write_tables(
        tmp_path / "quantities",
        {
            (f"{RUN}-wy2010", 2010): SYNTHETIC,
            (RUN, 2013): SYNTHETIC,
            ("a", 2013): short,
        },
    )
    inputs = tmp_path / "inputs.json"
    inputs.write_text("{}")
    out = tmp_path / "results"

    arguments = ["--quantities", str(quantities), "--inputs", str(inputs)]
    assert appraisal.main([*arguments, "--out", str(out)]) == 0

    statuses = {
        (r["run"], r["model_year"]): r["status"] for r in read(out / "runs_used.csv")
    }
    assert statuses[RUN, "2030"] == "appraised"
    assert statuses[f"{RUN}-wy2010", "2030"] == "compared"


def test_a_table_whose_steps_do_not_fill_the_year_stops_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    quantities = write_tables(
        tmp_path / "quantities", {(RUN, 2013): SYNTHETIC}, step_hours=1000
    )
    inputs = tmp_path / "inputs.json"
    inputs.write_text("{}")
    arguments = ["--quantities", str(quantities), "--inputs", str(inputs)]

    assert appraisal.main([*arguments, "--out", str(tmp_path / "results")]) == 1

    assert "sum to 8000.0 hours, not 8760" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()


def test_an_unknown_run_or_input_is_reported_not_raised(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    quantities = write_tables(tmp_path / "quantities", {(RUN, 2013): SYNTHETIC})
    inputs = tmp_path / "inputs.json"
    inputs.write_text("{}")
    arguments = ["--quantities", str(quantities), "--out", str(tmp_path / "results")]

    assert appraisal.main([*arguments, "--inputs", str(inputs), "--run", "nope"]) == 1
    assert f"no complete prices for run 'nope'; the tables hold {RUN}" in (
        capsys.readouterr().err
    )

    inputs.write_text(json.dumps({"site": {"steam": 40}}))
    assert appraisal.main([*arguments, "--inputs", str(inputs)]) == 1
    assert "unknown key site.steam" in capsys.readouterr().err


# --- real prices (local check) ----------------------------------------------------


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> dict[int, Any]:
    """The reference pathway's prices, through quantity tables as a project has them."""
    files = {year: REAL_PRICES / f"sector_wy2013_{year}.json" for year in REAL_YEARS}
    if not all(path.is_file() for path in files.values()):
        pytest.skip(f"no price files under {REAL_PRICES}")
    years = {}
    for year, path in files.items():
        data = json.loads(path.read_text())
        # the page reads the gas price as the year's mean, rounded to cents
        gas = round(sum(data["gas"]) / len(data["gas"]), 2)
        years[year] = (data["el"], gas, data["co2"])
    folder = write_tables(tmp_path_factory.mktemp("real"), {(RUN, 2013): years})
    series, dropped = appraisal.load_series(folder)
    assert dropped == []
    return series[RUN, "2013"]


def test_real_prices_the_base_case(real: dict[int, Any]) -> None:
    result = appraisal.appraise(real, appraisal.defaults(), "hp_base")

    assert result.npv == money(78_934_203)
    assert result.irr == pytest.approx(0.23560, abs=RATE)
    assert result.payback == pytest.approx(5.763, abs=YEARS)
    assert result.payback_discounted == pytest.approx(6.656, abs=YEARS)
    assert result.equity_irr == pytest.approx(0.34809, abs=RATE)
    assert result.min_dscr == pytest.approx(1.762, abs=YEARS)
    assert result.co2_avoided == pytest.approx(753_500, abs=1)
    assert (result.capex.plant, result.capex.grant) == (39_000_000, 11_700_000)
    assert result.capex.grid == money(325_217)
    assert result.capex.net == money(27_625_217)
    assert result.capex.add_mw == pytest.approx(3.6957, abs=5e-5)
    assert appraisal.verdict(result, 7) == "yes"


@pytest.mark.parametrize(
    ("over", "npv", "irr", "payback", "discounted", "equity_irr", "dscr"),
    [
        ({"carbon": "market"}, 5_799_390, 0.08886, 8.795, 13.906, 0.14455, 1.153),
        ({"carbon": 100}, -8_736_922, -0.01072, None, None, -0.04464, 0.563),
        ({"grant": 0.0}, 69_817_594, 0.18517, 6.791, 8.027, 0.26591, 1.365),
        ({"grant": "auction"}, 82_840_981, 0.22587, 5.036, 6.167, 0.36607, 2.482),
    ],
)
def test_real_prices_carbon_and_support_views(
    real: dict[int, Any],
    over: dict[str, float | str],
    npv: float,
    irr: float,
    payback: float | None,
    discounted: float | None,
    equity_irr: float,
    dscr: float,
) -> None:
    result = appraisal.appraise(real, case(**over), "hp_base")

    assert result.npv == money(npv)
    assert result.irr == pytest.approx(irr, abs=RATE)
    assert result.equity_irr == pytest.approx(equity_irr, abs=RATE)
    assert result.min_dscr == pytest.approx(dscr, abs=YEARS)
    for got, want in (
        (result.payback, payback),
        (result.payback_discounted, discounted),
    ):
        assert got == (want if want is None else pytest.approx(want, abs=YEARS))


@pytest.mark.parametrize(
    ("over", "npv"),
    [
        ({"cop": 1.8}, 59_723_839),
        ({"cop": 3.0}, 95_070_909),
        ({"capex": 2800}, 69_484_315),
        ({"capex": 1200}, 87_272_340),
        ({"wacc": 0.09}, 52_286_567),
        ({"wacc": 0.04}, 103_505_850),
        ({"grant": 0.4}, 81_973_073),
        ({"band": "none"}, 74_928_339),
        ({"band": "kept"}, 91_012_196),
        ({"carbon": 150}, 888_889),
        ({"carbon": 700}, 78_934_203),
    ],
)
def test_real_prices_one_assumption_changed(
    real: dict[int, Any], over: dict[str, float | str], npv: float
) -> None:
    assert appraisal.appraise(real, case(**over), "hp_base").npv == money(npv)


@pytest.mark.parametrize(
    ("option", "npv", "irr"),
    [
        ("hp_flex", 80_647_110, 0.23749),
        ("eb_flex", 46_808_822, 0.39916),
        ("hybrid", 127_063_026, 0.26659),
    ],
)
def test_real_prices_the_other_options(
    real: dict[int, Any], option: str, npv: float, irr: float
) -> None:
    result = appraisal.appraise(real, appraisal.defaults(), option)

    assert result.npv == money(npv)
    assert result.irr == pytest.approx(irr, abs=RATE)


def test_real_prices_the_first_year_by_cost_part(real: dict[int, Any]) -> None:
    p = appraisal.defaults()

    reference = appraisal.year_result(real, 2028, p, "gas")
    option = appraisal.year_result(real, 2028, p, "hp_base")

    assert reference.cost["gas"] == money(16_726_819)
    assert reference.cost["carbon"] == money(4_480_186)
    assert option.cost == {
        "gas": money(8_697_946),
        "carbon": money(2_329_697),
        "el_wholesale": money(5_069_621),
        "el_network": money(-14_513),
        "el_levies": money(446_074),
        "om": money(874_841),
    }


def test_real_prices_unit_costs_by_route(real: dict[int, Any]) -> None:
    years = [2028, 2030, 2035, 2040]

    costs = appraisal.route_costs(appraisal.defaults(), real, years)

    totals = {
        year: [sum(costs[year][route].values()) for route in ("gas", "hp", "eb")]
        for year in years
    }
    assert totals[2028] == pytest.approx([61.72, 53.73, 81.24], abs=0.005)
    assert totals[2030] == pytest.approx([62.01, 58.03, 91.23], abs=0.005)
    assert totals[2035] == pytest.approx([151.64, 78.29, 138.30], abs=0.005)
    assert totals[2040] == pytest.approx([199.20, 80.04, 142.37], abs=0.005)
    assert costs[2028]["hp"]["capital"] == pytest.approx(15.94, abs=0.005)
