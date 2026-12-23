"""Investor appraisal of an on-site investment that takes its prices from solved runs.

A site with a round-the-clock steam demand keeps its gas boilers and adds a heat pump,
an electrode boiler or both. One site is small against the system: it pays the
electricity, gas and carbon prices of the solved runs and does not move them, so no new
run is needed. The appraisal is the investor's private view: after tax, in real money,
discounted at the investor's cost of capital, against carrying on with gas boilers only.

    python analysis/investor_appraisal.py --quantities analysis/quantities \
        --inputs analysis/inputs.json --out analysis/results [--run <base run>]

Reads the quantity tables named in QUANTITIES (`<id>.csv` with the columns run,
weather_year, horizon and then the quantity's own, the last being value) and the
inputs file, and writes the tables named in OUTPUTS. The inputs file overrides
`defaults()` key by key, nested (`{"site": {"heat_mw": 45}}`) or dotted
(`{"site.heat_mw": 45}`); a missing key keeps its default and an unknown key is an
error. INPUTS says which keys each question to the user sets.

How a year is costed: every price step is served by the cheapest route allowed (heat
pump, electrode boiler, gas boiler), the electricity network charge follows the site's
yearly energy and peak, and the discount for steady use is found by iteration. Years
between two model years blend the two yearly results (not the prices), each computed
with the calendar year's charges. Years after the last model year repeat it for
`prices.hold_last_years` years; beyond that the appraisal is marked incomplete.

Money is in real euros of the price base of the runs, energy in MWh, power in MW.
"""

import argparse
import copy
import csv
import json
import math
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields
from itertools import pairwise
from pathlib import Path
from typing import Any, TypedDict, cast

import numpy as np
import numpy.typing as npt

INPUTS: dict[str, str] = {
    "site_location": (
        "Not read by this script: it picks the price region when the quantity "
        "site-electricity-price is extracted."
    ),
    "site_heat": "site.heat_mw: steam demand around the clock, MW.",
    "site_boiler_eff": (
        "site.boiler_eff: efficiency of the existing gas boilers as a share, "
        "0.90 for 90 %."
    ),
    "site_electricity": (
        "site.base_el_mwh: electricity the site uses today, MWh a year; "
        "site.base_el_peak_mw: its yearly peak at the grid connection, MW."
    ),
    "site_headroom": (
        "site.grid_headroom_mw: spare capacity of the existing grid connection, MW."
    ),
    "options": (
        "option: the id under `options` that the verdict, the cash flow and the "
        "sensitivities are about (first choice of the user); options.csv compares "
        "every defined option anyway. `gas` is the reference, never the choice."
    ),
    "hp_size": (
        "options.<id>.hp for every option with a heat pump (hp_base, hp_flex, "
        "hybrid): steam output of the heat pump, MW."
    ),
    "hp_cop": "tech.hp_cop: heat out per electricity in.",
    "hp_capex": "tech.hp_capex: installed cost, EUR per kW of steam output.",
    "start_year": (
        "fin.start: first year of operation. fin.build (year of the payment) is "
        "the year before unless set."
    ),
    "network_charge": (
        "el.net_capacity, EUR per kW and year; el.net_energy, EUR/MWh. The "
        "*_nosub pair applies from el.subsidy_end on."
    ),
    "band_rule": (
        "el.band_rule: `current` (the steady-use discount ends with el.band_end), "
        "`kept` (stays whatever the hours) or `none`."
    ),
    "levy_relief": "el.levies: levies on electricity after any relief, EUR/MWh.",
    "el_tax": "el.tax: electricity tax, EUR/MWh.",
    "gas_charges": (
        "gas.network: gas network charge, EUR/MWh in gas.network_base_year; "
        "gas.tax: energy tax on gas, EUR/MWh."
    ),
    "carbon_mode": (
        "carbon.mode: `model` (the run's own value), `market` (the path "
        "carbon.market by calendar year) or `cap` (never above carbon.cap)."
    ),
    "carbon_cap": "carbon.cap: EUR/t, read when carbon.mode is `cap`.",
    "support": (
        "support.mode: `grant` for the investment grant, and for no support too, "
        "then with support.grant 0; `auction` for the premium per tonne avoided "
        "(support.premium for support.premium_years)."
    ),
    "support_grant": (
        "support.grant: share of the plant cost the grant pays, 0.30 for 30 %; "
        "read when support.mode is `grant`."
    ),
    "wacc": "fin.wacc: cost of capital, real and after tax, as a share (0.06).",
    "hurdle_payback": "fin.hurdle_payback: longest payback the investor accepts, years",
    "loan": (
        "fin.debt_share: loan share of the net investment, 0.60 for 60 %; "
        "fin.debt_rate: real interest as a share, 0.03; fin.debt_tenor: years."
    ),
    "tax": "fin.tax: tax on profit as a share, 0.30 for 30 %.",
}

QUANTITIES: tuple[str, ...] = ("site-electricity-price", "gas-price", "carbon-price")

OUTPUTS: dict[str, tuple[str, ...]] = {
    "summary.csv": (
        "case",
        "option",
        "option_label",
        "run",
        "weather_year",
        "complete",
        "verdict",
        "npv_eur",
        "irr",
        "payback_years",
        "payback_discounted_years",
        "equity_irr",
        "min_dscr",
        "capex_plant_eur",
        "capex_grid_eur",
        "grant_eur",
        "capex_net_eur",
        "add_mw",
        "co2_avoided_t",
        "first_year_saving_eur",
        "mean_saving_eur",
        "electrified_share",
    ),
    "verdict.csv": ("metric", "value", "unit", "note"),
    "cash_flow.csv": (
        "case",
        "case_label",
        "year",
        "cash_flow_eur_m",
        "discounted_eur_m",
        "running_total_eur_m",
    ),
    "steam_cost.csv": ("year", "route", "route_label", "component", "eur_per_mwh"),
    "options.csv": (
        "option",
        "option_label",
        "capex_net_eur_m",
        "npv_eur_m",
        "irr",
        "payback_years",
        "electrified_share",
        "co2_avoided_kt",
    ),
    "sensitivity.csv": (
        "lever",
        "side",
        "label",
        "npv_eur_m",
        "delta_eur_m",
        "base_npv_eur_m",
    ),
    "price_outlook.csv": ("run", "weather_year", "model_year", "electricity_mean"),
    "carbon_price.csv": ("year", "view", "eur_per_t"),
    "runs_used.csv": ("run", "weather_year", "model_year", "status"),
    "not_shown.csv": ("item", "value", "note"),
}

PREFIX = ("run", "weather_year", "horizon")
COLUMNS: dict[str, tuple[str, ...]] = {
    "site-electricity-price": ("step", "hours", "value"),
    "gas-price": ("value",),
    "carbon-price": ("value",),
}

HOURS_PER_YEAR = 8760
HOURS_TOLERANCE = 1.0
REFERENCE = "gas"
ROUTE_OPTIONS = {"hp": "hp_base", "eb": "eb_flex"}
BAND_RULES = ("current", "none", "kept")
CARBON_MODES = ("model", "cap", "market")
SUPPORT_MODES = ("grant", "auction")
HP_MODES = ("must", "flex")
NULLABLE = frozenset({"el.subsidy_end", "el.band_end", "fin.build"})
# A boiler's efficiency on the lower heating value can pass 1; a percentage cannot hide.
MAX_EFFICIENCY = 1.2
BAND_PASSES = 3
IRR_LOW, IRR_HIGH, IRR_STEPS = -0.9, 3.0, 80
COP_LOW, COP_HIGH = 1.8, 3.0
CAPEX_HIGH, CAPEX_LOW = 2800.0, 1200.0
WACC_HIGH, WACC_LOW = 0.09, 0.04
GRANT_HIGH = 0.4
NEAR_BASE_EUR = 5e4
MILLION = 1e6
TOTAL_TOLERANCE = 1e-6
FACTOR_TOLERANCE = 1e-9
RATE_EPSILON = 1e-9

MARKET_PATH = "on the market path"
MODEL_PATH = "as in the model run"
Lever = tuple[str, dict[str, float | str], str, dict[str, float | str], str]
LEVERS: tuple[Lever, ...] = (
    (
        "Carbon price paid",
        {"carbon": "market"},
        MARKET_PATH,
        {"carbon": "model"},
        MODEL_PATH,
    ),
    ("Heat pump efficiency", {"cop": COP_LOW}, "COP 1.8", {"cop": COP_HIGH}, "COP 3.0"),
    (
        "Heat pump cost",
        {"capex": CAPEX_HIGH},
        "2,800 EUR/kW",
        {"capex": CAPEX_LOW},
        "1,200 EUR/kW",
    ),
    (
        "Cost of capital",
        {"wacc": WACC_HIGH},
        "9 % real",
        {"wacc": WACC_LOW},
        "4 % real",
    ),
    ("Public support", {"grant": 0.0}, "none", {"grant": GRANT_HIGH}, "40 % grant"),
    (
        "Network discount",
        {"band": "none"},
        "none from the start",
        {"band": "kept"},
        "kept for the whole life",
    ),
)
ROUTE_LABELS = {"gas": "Gas boiler", "hp": "Heat pump", "eb": "Electrode boiler"}
COMPONENT_LABELS = {
    "capital": "Investment, spread over the life",
    "gas": "Gas",
    "el": "Wholesale electricity",
    "network": "Network charge",
    "adders": "Levies and taxes",
    "carbon": "Carbon",
    "om": "Upkeep",
}

FloatArray = npt.NDArray[np.float64]
Row = dict[str, object]
SeriesKey = tuple[str, str]
Case = Mapping[str, float | str]


# --- inputs -----------------------------------------------------------------------


class Site(TypedDict):
    """The site today."""

    heat_mw: float
    boiler_eff: float
    boiler_vom: float
    base_el_mwh: float
    base_el_peak_mw: float
    grid_headroom_mw: float


class Tech(TypedDict):
    """Heat pump (hp) and electrode boiler (eb)."""

    hp_cop: float
    hp_capex: float
    hp_fom: float
    hp_vom: float
    hp_avail: float
    eb_eff: float
    eb_capex: float
    eb_fom: float
    eb_vom: float
    life: int


class Electricity(TypedDict):
    """What lies between the wholesale price and the delivered price."""

    net_capacity: float
    net_energy: float
    net_capacity_nosub: float
    net_energy_nosub: float
    subsidy_end: int | None
    band: list[list[float]]
    band_rule: str
    band_end: int | None
    band_min_energy_mwh: float
    levies: float
    tax: float
    concession: float
    supply: float
    bkz: float


class Gas(TypedDict):
    """Charges on gas and its emission factor."""

    network: float
    network_growth: float
    network_base_year: int
    levies: float
    tax: float
    ef: float


class Carbon(TypedDict):
    """Which carbon price the site pays."""

    mode: str
    cap: float
    market: list[list[float]]


class Support(TypedDict):
    """Public support: a grant on the plant cost or a premium per tonne avoided."""

    mode: str
    grant: float
    grant_cap: float
    premium: float
    premium_years: int
    premium_ef: float


class Finance(TypedDict):
    """The investor's terms."""

    start: int
    build: int | None
    wacc: float
    tax: float
    depreciation: int
    debt_share: float
    debt_rate: float
    debt_tenor: int
    hurdle_payback: float


class PriceRules(TypedDict):
    """How the yearly prices are stretched over the asset's life."""

    hold_last_years: int


class Option(TypedDict):
    """One plant to appraise: MW of steam, and whether the heat pump must run."""

    label: str
    hp: float
    eb: float
    hp_mode: str


class Params(TypedDict):
    """Every input of the appraisal."""

    site: Site
    tech: Tech
    el: Electricity
    gas: Gas
    carbon: Carbon
    support: Support
    fin: Finance
    prices: PriceRules
    options: dict[str, Option]
    option: str
    eb_margins: list[float | None]
    unit_cost_years: list[int]


def defaults() -> Params:
    """Return the reference case's inputs: a 40 MW steam user, German 2026 charges."""
    return {
        "site": {
            "heat_mw": 40.0,
            "boiler_eff": 0.90,
            "boiler_vom": 1.2,
            "base_el_mwh": 150000.0,
            "base_el_peak_mw": 19.0,
            "grid_headroom_mw": 5.0,
        },
        "tech": {
            "hp_cop": 2.3,
            "hp_capex": 1950.0,
            "hp_fom": 0.0013,
            "hp_vom": 3.6,
            "hp_avail": 0.96,
            "eb_eff": 0.99,
            "eb_capex": 150.0,
            "eb_fom": 0.009,
            "eb_vom": 0.6,
            "life": 20,
        },
        "el": {
            "net_capacity": 122.22,
            "net_energy": 2.3,
            "net_capacity_nosub": 218.31,
            "net_energy_nosub": 4.2,
            "subsidy_end": 2030,
            "band": [[8000, 0.10], [7500, 0.15], [7000, 0.20]],
            "band_rule": "current",
            "band_end": 2032,
            "band_min_energy_mwh": 10000.0,
            "levies": 2.6,
            "tax": 0.5,
            "concession": 0.0,
            "supply": 3.0,
            "bkz": 88.0,
        },
        "gas": {
            "network": 4.2,
            "network_growth": 0.04,
            "network_base_year": 2026,
            "levies": 0.1,
            "tax": 4.12,
            "ef": 0.2016,
        },
        "carbon": {
            "mode": "model",
            "cap": 150.0,
            "market": [[2026, 90], [2030, 100], [2040, 180]],
        },
        "support": {
            "mode": "grant",
            "grant": 0.30,
            "grant_cap": 20e6,
            "premium": 130.0,
            "premium_years": 5,
            "premium_ef": 0.202,
        },
        "fin": {
            "start": 2028,
            "build": None,
            "wacc": 0.06,
            "tax": 0.30,
            "depreciation": 10,
            "debt_share": 0.60,
            "debt_rate": 0.03,
            "debt_tenor": 10,
            "hurdle_payback": 7.0,
        },
        "prices": {"hold_last_years": 4},
        "options": {
            "gas": _option("Gas boilers only", 0, 0, "flex"),
            "hp_base": _option("Heat pump, running around the clock", 20, 0, "must"),
            "hp_flex": _option(
                "Heat pump, running when cheaper than gas", 20, 0, "flex"
            ),
            "eb_flex": _option("Electrode boiler in cheap hours", 0, 20, "flex"),
            "hybrid": _option("Heat pump plus electrode boiler", 20, 20, "flex"),
        },
        "option": "hp_base",
        "eb_margins": [0, 5, 10, 20, 35, 60, 100, None],
        "unit_cost_years": [2028, 2030, 2035, 2040],
    }


def _option(label: str, hp: float, eb: float, hp_mode: str) -> Option:
    return {"label": label, "hp": float(hp), "eb": float(eb), "hp_mode": hp_mode}


def merge_inputs(base: Params, overrides: Mapping[str, Any]) -> Params:
    """Return `base` with the keys of the inputs file laid over it, nested or dotted."""
    merged = cast("dict[str, Any]", copy.deepcopy(base))
    for path, value in _leaves(overrides, ()):
        _set(merged, path, value)
    params = cast("Params", merged)
    _check(params)
    return params


def _leaves(
    tree: Mapping[str, Any], prefix: tuple[str, ...]
) -> Iterator[tuple[tuple[str, ...], Any]]:
    for key, value in tree.items():
        path = (*prefix, *str(key).split("."))
        if isinstance(value, Mapping):
            yield from _leaves(value, path)
        else:
            yield path, value


def _set(tree: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    name = ".".join(path)
    node = tree
    for depth, part in enumerate(path[:-1]):
        if path[:depth] == ("options",) and part not in node:
            node[part] = _option(part, 0, 0, "flex")
        if part not in node or not isinstance(node[part], dict):
            msg = f"inputs: unknown key {name} (no group {'.'.join(path[: depth + 1])})"
            raise ValueError(msg)
        node = node[part]
    leaf = path[-1]
    if leaf not in node or isinstance(node[leaf], dict):
        msg = f"inputs: unknown key {name}; the keys there are {', '.join(node)}"
        raise ValueError(msg)
    node[leaf] = _typed(name, node[leaf], value)


def _typed(name: str, default: Any, value: Any) -> Any:
    """`value` if it has the kind of the default it replaces."""
    number = isinstance(value, int | float) and not isinstance(value, bool)
    if value is None and name in NULLABLE:
        return None
    if isinstance(default, str):
        fits, kind = isinstance(value, str), "a text"
    elif isinstance(default, list):
        fits, kind = isinstance(value, list), "a list"
    else:
        fits, kind = number, "a number"
    if not fits:
        msg = f"inputs: {name} must be {kind}, got {value!r}"
        raise TypeError(msg)
    if isinstance(default, int) and float(value).is_integer():
        return int(value)
    return value


def _check(p: Params) -> None:
    options = p["options"]
    problems = [
        f"{name} is {value!r}, not one of {', '.join(allowed)}"
        for name, value, allowed in (
            ("el.band_rule", p["el"]["band_rule"], BAND_RULES),
            ("carbon.mode", p["carbon"]["mode"], CARBON_MODES),
            ("support.mode", p["support"]["mode"], SUPPORT_MODES),
            *(
                (f"options.{key}.hp_mode", option["hp_mode"], HP_MODES)
                for key, option in options.items()
            ),
        )
        if value not in allowed
    ]
    shares = (
        ("site.boiler_eff", p["site"]["boiler_eff"], MAX_EFFICIENCY),
        ("tech.eb_eff", p["tech"]["eb_eff"], MAX_EFFICIENCY),
        ("tech.hp_avail", p["tech"]["hp_avail"], 1.0),
        ("support.grant", p["support"]["grant"], 1.0),
        ("fin.wacc", p["fin"]["wacc"], 1.0),
        ("fin.tax", p["fin"]["tax"], 1.0),
        ("fin.debt_share", p["fin"]["debt_share"], 1.0),
        ("fin.debt_rate", p["fin"]["debt_rate"], 1.0),
    )
    problems += [
        f"{name} is {value!r}: give it as a share, 0.3 for 30 %"
        for name, value, top in shares
        if not 0 <= value <= top
    ]
    if REFERENCE not in options:
        problems.append(f"options has no reference `{REFERENCE}`")
    if p["option"] not in options or p["option"] == REFERENCE:
        choices = ", ".join(key for key in options if key != REFERENCE)
        problems.append(f"option is {p['option']!r}, not one of {choices}")
    if problems:
        msg = f"inputs: {'; '.join(problems)}"
        raise ValueError(msg)


def read_inputs(path: Path) -> Params:
    """`defaults()` with the inputs file at `path` laid over it."""
    overrides = json.loads(path.read_text())
    if not isinstance(overrides, dict):
        msg = f"{path}: expected a JSON object of inputs"
        raise TypeError(msg)
    return merge_inputs(defaults(), overrides)


def build_year(p: Params) -> int:
    """Return the year the investment is paid: `fin.build`, else the year before."""
    build = p["fin"]["build"]
    return p["fin"]["start"] - 1 if build is None else build


# --- prices -----------------------------------------------------------------------


@dataclass(frozen=True)
class YearPrices:
    """One model year's prices: electricity per step, gas and carbon as one value."""

    el: FloatArray
    hours: FloatArray
    gas: float
    co2: float


Series = dict[int, YearPrices]


def read_table(folder: Path, quantity: str) -> list[dict[str, str]]:
    """Return the rows of one quantity table; its header must be the declared one."""
    path = folder / f"{quantity}.csv"
    expected = [*PREFIX, *COLUMNS[quantity]]
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != expected:
            msg = f"{path}: columns are {reader.fieldnames}, expected {expected}"
            raise ValueError(msg)
        return list(reader)


def _horizon(row: Mapping[str, str], quantity: str) -> int:
    try:
        return int(row["horizon"])
    except ValueError:
        msg = (
            f"{quantity}: run {row['run']} has a row whose horizon (model year) is "
            f"{row['horizon']!r}; the appraisal needs a calendar year"
        )
        raise ValueError(msg) from None


def _first_values(rows: list[dict[str, str]]) -> dict[tuple[str, ...], float]:
    """One value per (run, weather year, horizon), per (run, horizon), per horizon."""
    found: dict[tuple[str, ...], float] = {}
    for row in rows:
        run, weather, horizon = (row[k] for k in PREFIX)
        for key in ((run, weather, horizon), (run, horizon), (horizon,)):
            found.setdefault(key, float(row["value"]))
    return found


def load_series(
    folder: Path,
) -> tuple[dict[SeriesKey, Series], list[tuple[str, str, int, str]]]:
    """Return the price series per (run, weather year), and the model years left out.

    A run without a gas price takes the gas price another run has for the same model
    year (one fuel cost table serves them all). A carbon price is only taken from the
    run itself. Step hours come from the table and must sum to a year.
    """
    steps: dict[tuple[str, str, int], tuple[list[float], list[float]]] = {}
    for row in read_table(folder, "site-electricity-price"):
        horizon = _horizon(row, "site-electricity-price")
        key = (row["run"], row["weather_year"], horizon)
        hours, values = steps.setdefault(key, ([], []))
        hours.append(float(row["hours"]))
        values.append(float(row["value"]))
    gas = _first_values(read_table(folder, "gas-price"))
    carbon = _first_values(read_table(folder, "carbon-price"))
    series: dict[SeriesKey, Series] = {}
    dropped: list[tuple[str, str, int, str]] = []
    for (run, weather, horizon), (hours, values) in steps.items():
        total = sum(hours)
        if abs(total - HOURS_PER_YEAR) > HOURS_TOLERANCE:
            msg = (
                f"site-electricity-price: the steps of {run} {horizon} sum to "
                f"{total:.1f} hours, not {HOURS_PER_YEAR}"
            )
            raise ValueError(msg)
        year = str(horizon)
        gas_keys = ((run, weather, year), (run, year), (year,))
        gas_price = next((gas[k] for k in gas_keys if k in gas), None)
        carbon_keys = ((run, weather, year), (run, year))
        co2 = next((carbon[k] for k in carbon_keys if k in carbon), None)
        if gas_price is None or co2 is None:
            missing = "gas-price" if gas_price is None else "carbon-price"
            dropped.append((run, weather, horizon, f"left out: no {missing}"))
            continue
        series.setdefault((run, weather), {})[horizon] = YearPrices(
            el=np.asarray(values, dtype=np.float64),
            hours=np.asarray(hours, dtype=np.float64),
            gas=gas_price,
            co2=co2,
        )
    return series, dropped


def pick_base(series: Mapping[SeriesKey, Series], run: str | None) -> SeriesKey:
    """Return the series to appraise on: of `run`, else of any run, the longest one.

    Among equally long series the run with the shortest name wins: a setup's own
    run carries its name, and its repeats for other weather years add to it.
    """
    fitting = [key for key in series if run is None or key[0] == run]
    if fitting:
        return min(fitting, key=lambda key: (-len(series[key]), len(key[0]), key))
    have = ", ".join(sorted({key[0] for key in series})) or "none"
    msg = f"no complete prices for run {run!r}; the tables hold {have}"
    raise ValueError(msg)


# --- delivered prices -------------------------------------------------------------


def carbon_price(pr: YearPrices, p: Params, year: int) -> float:
    """Return the carbon price the site pays in `year`, EUR/t."""
    carbon = p["carbon"]
    if carbon["mode"] == "cap":
        return min(pr.co2, carbon["cap"])
    if carbon["mode"] == "market":
        path = carbon["market"]
        if year <= path[0][0]:
            return float(path[0][1])
        for (y0, v0), (y1, v1) in pairwise(path):
            if year <= y1:
                return float(v0 + (v1 - v0) * (year - y0) / (y1 - y0))
        return float(path[-1][1])
    return pr.co2


def gas_adders(year: int, p: Params) -> float:
    """Network charge, levies and tax on a MWh of gas in `year`."""
    gas = p["gas"]
    grown = (1 + gas["network_growth"]) ** max(0, year - gas["network_base_year"])
    return gas["network"] * grown + gas["levies"] + gas["tax"]


def band_factor(hours: float, energy: float, year: int, p: Params) -> float:
    """Return the share of the network charge a steady user pays (1 = no discount)."""
    el = p["el"]
    if el["band_rule"] == "none":
        return 1.0
    ended = el["band_end"] is not None and year >= el["band_end"]
    if el["band_rule"] == "current" and ended:
        return 1.0
    if energy < el["band_min_energy_mwh"]:
        return 1.0
    used = hours
    if el["band_rule"] == "kept":
        used = max(hours, p["site"]["base_el_mwh"] / p["site"]["base_el_peak_mw"])
    return next((factor for floor, factor in el["band"] if used >= floor), 1.0)


def net_prices(year: int, p: Params) -> tuple[float, float]:
    """Return the network charge of `year`: EUR per kW and year, EUR per MWh."""
    el = p["el"]
    if el["subsidy_end"] is not None and year >= el["subsidy_end"]:
        return el["net_capacity_nosub"], el["net_energy_nosub"]
    return el["net_capacity"], el["net_energy"]


@dataclass(frozen=True)
class NetworkBill:
    """A year's network charge and the prices and discount behind it."""

    factor: float
    cost: float
    cap: float
    en: float


def network_bill(energy: float, peak: float, year: int, p: Params) -> NetworkBill:
    """Return the network charge for `energy` MWh at a yearly peak of `peak` MW."""
    factor = band_factor(energy / peak, energy, year, p)
    cap, en = net_prices(year, p)
    cost = factor * (cap * 1000 * peak + en * energy)
    return NetworkBill(factor=factor, cost=cost, cap=cap, en=en)


def el_adders(p: Params) -> float:
    """Levies, tax, concession fee and supplier margin on a MWh of electricity."""
    el = p["el"]
    return el["levies"] + el["tax"] + el["concession"] + el["supply"]


# --- one year of operation --------------------------------------------------------


@dataclass(frozen=True)
class Operation:
    """One year of running an option: energy, peak, discount and cost by part."""

    option: str
    year: int
    heat: float
    hp_heat: float
    eb_heat: float
    gas_heat: float
    el_mwh: float
    gas_mwh: float
    peak: float
    hp_hours: float
    eb_hours: float
    eb_margin: float
    co2: float
    carbon_price: float
    c_gas: float
    site_hours: float
    band_base: float
    band_with: float
    cost: dict[str, float]
    total: float


def operate(pr: YearPrices, year: int, p: Params, option: str) -> Operation:
    """Return the cheapest year of `option` at prices `pr` and the charges of `year`.

    An electrode boiler that runs in few hours lowers the site's full-load hours and
    adds to its peak, so being cheaper than gas in a step is not enough: it only runs
    where it is cheaper by a margin. Each margin is tried, the cheapest year kept.
    """
    if not p["options"][option]["eb"]:
        return operate_at(pr, year, p, option, 0.0)
    best: Operation | None = None
    for margin in p["eb_margins"]:
        result = operate_at(pr, year, p, option, math.inf if margin is None else margin)
        if best is None or result.total < best.total - TOTAL_TOLERANCE:
            best = result
    if best is None:
        msg = "inputs: eb_margins is empty"
        raise ValueError(msg)
    return best


def operate_at(
    pr: YearPrices, year: int, p: Params, option: str, eb_margin: float
) -> Operation:
    """One year of `option` with the electrode boiler held back by `eb_margin` EUR/MWh.

    The discount for steady use depends on the energy and peak the option itself adds,
    so the year is run again with the discount it lands in, at most three passes.
    """
    o, site, tech = p["options"][option], p["site"], p["tech"]
    demand = site["heat_mw"]
    paid = carbon_price(pr, p, year)
    adders = gas_adders(year, p)
    c_gas = (pr.gas + adders + p["gas"]["ef"] * paid) / site["boiler_eff"]
    c_gas += site["boiler_vom"]
    base = network_bill(site["base_el_mwh"], site["base_el_peak_mw"], year, p)
    hp_cap = o["hp"] * tech["hp_avail"]
    must_run = o["hp_mode"] == "must"
    factor = base.factor
    for _ in range(BAND_PASSES):
        el_cost = pr.el + (factor * base.en + el_adders(p))
        c_hp = el_cost / tech["hp_cop"] + tech["hp_vom"]
        c_eb = el_cost / tech["eb_eff"] + tech["eb_vom"]
        hp_on = ((c_hp < c_gas) | must_run) & (hp_cap > 0)
        q_hp = np.where(hp_on, min(hp_cap, demand), 0.0)
        rest = demand - q_hp
        eb_on = (rest > 0) & (c_eb < c_gas - eb_margin) & (o["eb"] > 0)
        q_eb = np.where(eb_on, np.minimum(o["eb"], rest), 0.0)
        gas_heat = float(np.sum((rest - q_eb) * pr.hours))
        draw = q_hp / tech["hp_cop"] + q_eb / tech["eb_eff"]
        el_mwh = float(np.sum(draw * pr.hours))
        peak = float(np.max(draw, initial=0.0))
        hp_heat = float(np.sum(q_hp * pr.hours))
        eb_heat = float(np.sum(q_eb * pr.hours))
        with_project = network_bill(
            site["base_el_mwh"] + el_mwh, site["base_el_peak_mw"] + peak, year, p
        )
        gas_mwh = gas_heat / site["boiler_eff"]
        cost = {
            "gas": gas_mwh * (pr.gas + adders),
            "carbon": gas_mwh * p["gas"]["ef"] * paid,
            "el_wholesale": float(np.sum(draw * pr.hours * pr.el)),
            "el_network": with_project.cost - base.cost,
            "el_levies": el_mwh * el_adders(p),
            "om": hp_heat * tech["hp_vom"]
            + eb_heat * tech["eb_vom"]
            + gas_heat * site["boiler_vom"]
            + o["hp"] * 1000 * tech["hp_capex"] * tech["hp_fom"]
            + o["eb"] * 1000 * tech["eb_capex"] * tech["eb_fom"],
        }
        result = Operation(
            option=option,
            year=year,
            heat=demand * float(np.sum(pr.hours)),
            hp_heat=hp_heat,
            eb_heat=eb_heat,
            gas_heat=gas_heat,
            el_mwh=el_mwh,
            gas_mwh=gas_mwh,
            peak=peak,
            hp_hours=float(np.sum(pr.hours[hp_on])),
            eb_hours=float(np.sum(pr.hours[eb_on])),
            eb_margin=eb_margin,
            co2=gas_mwh * p["gas"]["ef"],
            carbon_price=paid,
            c_gas=c_gas,
            site_hours=(site["base_el_mwh"] + el_mwh)
            / (site["base_el_peak_mw"] + peak),
            band_base=base.factor,
            band_with=with_project.factor,
            cost=cost,
            total=sum(cost.values()),
        )
        if abs(with_project.factor - factor) < FACTOR_TOLERANCE:
            break
        factor = with_project.factor
    return result


# --- the asset's life -------------------------------------------------------------


def bracket(
    series: Series, year: int, hold_last_years: int
) -> list[tuple[int, float]] | None:
    """Return the model years standing for `year` with their weights; None if none."""
    years = sorted(series)
    if not years:
        return None
    if year <= years[0]:
        return [(years[0], 1.0)]
    if year >= years[-1]:
        return None if year > years[-1] + hold_last_years else [(years[-1], 1.0)]
    for low, high in pairwise(years):
        if low <= year <= high:
            weight = (year - low) / (high - low)
            return [(low, 1.0)] if weight == 0 else [(low, 1 - weight), (high, weight)]
    return None


def blend(parts: Sequence[tuple[Operation, float]]) -> Operation:
    """Return the weighted mean of yearly results, number by number."""
    parts = [(result, weight) for result, weight in parts if weight] or parts[:1]
    first = parts[0][0]
    if len(parts) == 1:
        return first
    values: dict[str, Any] = {}
    for spec in fields(first):
        value = getattr(first, spec.name)
        if isinstance(value, float):
            values[spec.name] = sum(getattr(o, spec.name) * w for o, w in parts)
        elif isinstance(value, dict):
            values[spec.name] = {k: sum(o.cost[k] * w for o, w in parts) for k in value}
        else:
            values[spec.name] = value
    return Operation(**values)


def year_result(series: Series, year: int, p: Params, option: str) -> Operation | None:
    """Return the calendar year `year` of `option`, blended from model years near it."""
    around = bracket(series, year, p["prices"]["hold_last_years"])
    if around is None:
        return None
    return blend([(operate(series[y], year, p, option), w) for y, w in around])


@dataclass(frozen=True)
class Capex:
    """The investment: plant, grid connection, grant, what is left to finance."""

    plant: float
    grid: float
    grant: float
    net: float
    add_mw: float


def capex(p: Params, option: str) -> Capex:
    """Return the investment of `option`, with the connection beyond the spare one."""
    o, tech, support = p["options"][option], p["tech"], p["support"]
    plant = o["hp"] * 1000 * tech["hp_capex"] + o["eb"] * 1000 * tech["eb_capex"]
    draw = o["hp"] / tech["hp_cop"] + o["eb"] / tech["eb_eff"]
    add_mw = max(0.0, draw - p["site"]["grid_headroom_mw"])
    grid = add_mw * 1000 * p["el"]["bkz"]
    grant = 0.0
    if support["mode"] == "grant":
        grant = min(support["grant"] * plant, support["grant_cap"])
    return Capex(
        plant=plant, grid=grid, grant=grant, net=plant + grid - grant, add_mw=add_mw
    )


def irr(flows: Sequence[float]) -> float | None:
    """Return the rate at which `flows` are worth zero, by bisection; None if none."""

    def worth(rate: float) -> float:
        return sum(flow / (1 + rate) ** i for i, flow in enumerate(flows))

    low, high = IRR_LOW, IRR_HIGH
    if worth(low) * worth(high) > 0:
        return None
    for _ in range(IRR_STEPS):
        middle = (low + high) / 2
        if worth(low) * worth(middle) <= 0:
            high = middle
        else:
            low = middle
    return (low + high) / 2


@dataclass(frozen=True)
class YearRow:
    """One year of the asset's life against the reference."""

    year: int
    ref: Operation
    opt: Operation
    premium: float
    saving: float
    co2_avoided: float
    cash: float


@dataclass(frozen=True)
class Appraisal:
    """The appraisal of one option; the numbers are NaN or None while incomplete."""

    option: str
    complete: bool
    capex: Capex
    years: list[YearRow]
    flows: list[float] = field(default_factory=list)
    npv: float = math.nan
    irr: float | None = None
    payback: float | None = None
    payback_discounted: float | None = None
    equity_irr: float | None = None
    min_dscr: float | None = None
    co2_avoided: float = math.nan
    first_year_saving: float = math.nan
    mean_saving: float = math.nan
    electrified_share: float = math.nan


def _payback(flows: Sequence[float]) -> float | None:
    """Years of operation until the running total turns positive, within the year."""
    total = 0.0
    for i, flow in enumerate(flows):
        before = total
        total += flow
        if i > 0 and total >= 0:
            return i - 1 + (-before) / flow
    return None


def _equity(
    years: Sequence[YearRow], net: float, p: Params
) -> tuple[list[float], float]:
    """Return the owner's flows with an annuity loan, and the lowest payment cover."""
    fin = p["fin"]
    debt, rate, tenor = fin["debt_share"] * net, fin["debt_rate"], fin["debt_tenor"]
    annuity = debt / annuity_factor(rate, tenor) if debt > 0 else 0.0
    balance, cover = debt, math.inf
    flows = [-(net - debt)]
    for i, row in enumerate(years):
        service = interest = 0.0
        if i < tenor and debt > 0:
            interest = balance * rate
            service = annuity
            balance -= annuity - interest
            cover = min(cover, row.cash / annuity)
        flows.append(row.cash - service + fin["tax"] * interest)
    return flows, cover


def appraise(series: Series, p: Params, option: str) -> Appraisal:
    """Return the full appraisal of `option` against gas boilers only."""
    fin, support, cx = p["fin"], p["support"], capex(p, option)
    start, life = int(fin["start"]), int(p["tech"]["life"])
    depreciation = cx.net / fin["depreciation"]
    years: list[YearRow] = []
    for year in range(start, start + life):
        ref = year_result(series, year, p, REFERENCE)
        opt = year_result(series, year, p, option)
        if ref is None or opt is None:
            return Appraisal(option=option, complete=False, capex=cx, years=years)
        premium = 0.0
        if support["mode"] == "auction" and year < start + support["premium_years"]:
            electrified = opt.hp_heat + opt.eb_heat
            premium = support["premium"] * support["premium_ef"] * electrified
        saving = ref.total - opt.total + premium
        written_off = depreciation if year - start < fin["depreciation"] else 0.0
        cash = saving - fin["tax"] * (saving - written_off)
        row = YearRow(year, ref, opt, premium, saving, ref.co2 - opt.co2, cash)
        years.append(row)
    flows = [-cx.net, *(row.cash for row in years)]
    discounted = [flow / (1 + fin["wacc"]) ** i for i, flow in enumerate(flows)]
    equity, cover = _equity(years, cx.net, p)
    electrified = sum(row.opt.hp_heat + row.opt.eb_heat for row in years)
    return Appraisal(
        option=option,
        complete=True,
        capex=cx,
        years=years,
        flows=flows,
        npv=sum(discounted),
        irr=irr(flows),
        payback=_payback(flows),
        payback_discounted=_payback(discounted),
        equity_irr=irr(equity),
        min_dscr=cover if math.isfinite(cover) else None,
        co2_avoided=sum(row.co2_avoided for row in years),
        first_year_saving=years[0].saving,
        mean_saving=sum(row.saving for row in years) / len(years),
        electrified_share=electrified / sum(row.opt.heat for row in years),
    )


def verdict(appraisal: Appraisal, hurdle: float) -> str:
    """`yes` if worth it and paid back within the limit, `marginal` if only worth it."""
    if not appraisal.complete:
        return "incomplete"
    if appraisal.npv <= 0:
        return "no"
    in_time = appraisal.payback is not None and appraisal.payback <= hurdle
    return "yes" if in_time else "marginal"


# --- unit cost by route -----------------------------------------------------------


def steam_costs(
    pe: float, pr: YearPrices, year: int, p: Params, factor: float
) -> dict[str, dict[str, float]]:
    """Return the cost of a MWh of steam by route and part at electricity price `pe`."""
    paid, tech, site = carbon_price(pr, p, year), p["tech"], p["site"]
    net = factor * net_prices(year, p)[1]
    add = el_adders(p)
    return {
        "gas": {
            "fuel": pr.gas / site["boiler_eff"],
            "adders": gas_adders(year, p) / site["boiler_eff"],
            "carbon": p["gas"]["ef"] * paid / site["boiler_eff"],
            "om": site["boiler_vom"],
        },
        "hp": {
            "wholesale": pe / tech["hp_cop"],
            "network": net / tech["hp_cop"],
            "adders": add / tech["hp_cop"],
            "om": tech["hp_vom"],
        },
        "eb": {
            "wholesale": pe / tech["eb_eff"],
            "network": net / tech["eb_eff"],
            "adders": add / tech["eb_eff"],
            "om": tech["eb_vom"],
        },
    }


def annuity_factor(rate: float, years: float) -> float:
    """Return the present worth of one euro a year over `years` at `rate`."""
    if rate <= RATE_EPSILON:
        return years
    return float(1 / (rate / (1 - (1 + rate) ** -years)))


def capital_charge(p: Params) -> float:
    """Return the yearly charge per invested euro bringing after-tax worth to zero.

    Savings are taxed and depreciation is not, so a route whose unit cost equals the
    gas boiler's has a net present value of zero.
    """
    fin = p["fin"]
    shield = fin["tax"] * annuity_factor(fin["wacc"], fin["depreciation"])
    life = annuity_factor(fin["wacc"], p["tech"]["life"])
    return (1 - shield / fin["depreciation"]) / ((1 - fin["tax"]) * life)


def route_costs(
    p: Params, series: Series, years: Sequence[int]
) -> dict[int, dict[str, dict[str, float]]]:
    """EUR per MWh of steam by year, route and cost part.

    At the yearly mean electricity price and running all year; the investment (after
    the grant, with the grid connection) is spread over the life by `capital_charge`.
    The capital of the heat pump and electrode boiler routes is that of the options
    named in ROUTE_OPTIONS; a route whose option is not defined is left out.
    """
    tech, site = p["tech"], p["site"]
    charge = capital_charge(p)
    capital: dict[str, float] = {}
    hp, eb = (p["options"].get(ROUTE_OPTIONS[route]) for route in ("hp", "eb"))
    if hp is not None and hp["hp"] > 0:
        running = hp["hp"] * HOURS_PER_YEAR * tech["hp_avail"]
        capital["hp"] = capex(p, ROUTE_OPTIONS["hp"]).net * charge / running
    if eb is not None and eb["eb"] > 0:
        running = eb["eb"] * HOURS_PER_YEAR
        capital["eb"] = capex(p, ROUTE_OPTIONS["eb"]).net * charge / running
    out: dict[int, dict[str, dict[str, float]]] = {}
    for year in years:
        acc: dict[str, dict[str, float]] = {
            "gas": dict.fromkeys(("gas", "adders", "carbon", "om"), 0.0),
            **{
                route: {"capital": capital[route]}
                | dict.fromkeys(("el", "network", "adders", "om"), 0.0)
                for route in capital
            },
        }
        around = bracket(series, year, p["prices"]["hold_last_years"]) or []
        for model_year, weight in around:
            pr = series[model_year]
            mean = float(np.average(pr.el, weights=pr.hours))
            base = network_bill(site["base_el_mwh"], site["base_el_peak_mw"], year, p)
            cost = steam_costs(mean, pr, year, p, base.factor)
            capacity = base.factor * base.cap * 1000 / HOURS_PER_YEAR / tech["hp_avail"]
            hp_fixed = tech["hp_capex"] * 1000 * tech["hp_fom"] / HOURS_PER_YEAR
            parts = {
                "gas": {
                    "gas": cost["gas"]["fuel"],
                    "adders": cost["gas"]["adders"],
                    "carbon": cost["gas"]["carbon"],
                    "om": cost["gas"]["om"],
                },
                "hp": {
                    "el": cost["hp"]["wholesale"],
                    "network": cost["hp"]["network"] + capacity / tech["hp_cop"],
                    "adders": cost["hp"]["adders"],
                    "om": cost["hp"]["om"] + hp_fixed / tech["hp_avail"],
                },
                "eb": {
                    "el": cost["eb"]["wholesale"],
                    "network": cost["eb"]["network"] + capacity / tech["eb_eff"],
                    "adders": cost["eb"]["adders"],
                    "om": cost["eb"]["om"],
                },
            }
            for route, total in acc.items():
                for part, value in parts[route].items():
                    total[part] += value * weight
        out[year] = acc
    return out


# --- cases ------------------------------------------------------------------------


def apply_case(p: Params, over: Case) -> Params:
    """`p` with one view changed: carbon, cop, capex, wacc, grant or band.

    `carbon` is `model`, `market` or a cap in EUR/t; `grant` is `auction` or the
    grant's share of the plant cost; `band` is a rule for the steady-use discount.
    """
    q = copy.deepcopy(p)
    for key, value in over.items():
        if key == "carbon" and value in ("model", "market"):
            q["carbon"]["mode"] = str(value)
        elif key == "carbon":
            q["carbon"]["mode"], q["carbon"]["cap"] = "cap", float(value)
        elif key == "cop":
            q["tech"]["hp_cop"] = float(value)
        elif key == "capex":
            q["tech"]["hp_capex"] = float(value)
        elif key == "wacc":
            q["fin"]["wacc"] = float(value)
        elif key == "grant" and value == "auction":
            q["support"]["mode"] = "auction"
        elif key == "grant":
            q["support"]["mode"], q["support"]["grant"] = "grant", float(value)
        elif key == "band":
            q["el"]["band_rule"] = str(value)
        else:
            msg = f"no case key {key!r}"
            raise ValueError(msg)
    return q


def alts(p: Params) -> list[tuple[str, str, dict[str, float | str]]]:
    """Return the three assumptions that move the result most, each as another view."""
    model = p["carbon"]["mode"] == "model"
    cop = COP_HIGH if p["tech"]["hp_cop"] <= COP_LOW else COP_LOW
    wacc = WACC_LOW if p["fin"]["wacc"] >= WACC_HIGH else WACC_HIGH
    carbon_label = f"Carbon {MARKET_PATH if model else MODEL_PATH}"
    return [
        ("carbon", carbon_label, {"carbon": "market" if model else "model"}),
        ("cop", f"Heat pump efficiency of {cop:.1f}", {"cop": cop}),
        ("wacc", f"Cost of capital of {wacc * 100:.0f} %", {"wacc": wacc}),
    ]


# --- result tables ----------------------------------------------------------------


def _summary_row(case: str, key: SeriesKey, a: Appraisal, p: Params) -> Row:
    return {
        "case": case,
        "option": a.option,
        "option_label": p["options"][a.option]["label"],
        "run": key[0],
        "weather_year": key[1],
        "complete": a.complete,
        "verdict": verdict(a, p["fin"]["hurdle_payback"]),
        "npv_eur": a.npv,
        "irr": a.irr,
        "payback_years": a.payback,
        "payback_discounted_years": a.payback_discounted,
        "equity_irr": a.equity_irr,
        "min_dscr": a.min_dscr,
        "capex_plant_eur": a.capex.plant,
        "capex_grid_eur": a.capex.grid,
        "grant_eur": a.capex.grant,
        "capex_net_eur": a.capex.net,
        "add_mw": a.capex.add_mw,
        "co2_avoided_t": a.co2_avoided,
        "first_year_saving_eur": a.first_year_saving,
        "mean_saving_eur": a.mean_saving,
        "electrified_share": a.electrified_share,
    }


def _years_text(value: float | None, life: int) -> str:
    return f"not within {life} years" if value is None else f"{value:.1f} years"


def verdict_rows(a: Appraisal, market: Appraisal | None, p: Params) -> list[Row]:
    """Net present value, payback against the limit, return and CO2 avoided.

    `market` is the same option with carbon on the market path, given when the base
    case pays the run's own carbon price; it is reported when it is not a yes.
    """
    fin, life = p["fin"], int(p["tech"]["life"])
    hurdle = fin["hurdle_payback"]
    if not a.complete:
        note = f"prices cover only {len(a.years)} of the {life} years appraised"
        metrics = ("Net present value", "Payback", "Return", "CO2 avoided")
        return [{"metric": m, "value": None, "unit": "", "note": note} for m in metrics]
    word = verdict(a, hurdle)
    worth = f"verdict: {word}; after tax, at {fin['wacc'] * 100:.1f} % real"
    if word == "yes" and market is not None and verdict(market, hurdle) != "yes":
        worth += (
            f"; with carbon {MARKET_PATH}: {market.npv / MILLION:.1f} EUR million, "
            f"payback {_years_text(market.payback, life)}"
        )
    counted = _years_text(a.payback_discounted, life)
    owner = "n/a" if a.equity_irr is None else f"{a.equity_irr * 100:.0f} %"
    steam = sum(row.ref.co2 for row in a.years)
    yearly = a.co2_avoided / life / 1000
    return [
        {
            "metric": "Net present value",
            "value": round(a.npv / MILLION, 1),
            "unit": "EUR million",
            "note": worth,
        },
        {
            "metric": "Payback",
            "value": None if a.payback is None else round(a.payback, 1),
            "unit": "years",
            "note": f"limit {hurdle:g} years; {counted} counting the cost of capital",
        },
        {
            "metric": "Return",
            "value": None if a.irr is None else round(a.irr * 100, 1),
            "unit": "% a year",
            "note": f"owner's return with the loan: {owner}",
        },
        {
            "metric": "CO2 avoided",
            "value": round(a.co2_avoided / 1000),
            "unit": "kt",
            "note": (
                f"{yearly:.0f} kt a year, {a.co2_avoided / steam * 100:.0f} % of the "
                "steam's emissions"
            ),
        },
    ]


def cash_flow_rows(cases: Sequence[tuple[str, str, Params, Appraisal]]) -> list[Row]:
    """Return the yearly cash flow of the base case and of each other view that differs.

    Each case is discounted at its own cost of capital. Its label carries the end
    value and the year the running total turns positive.
    """
    rows: list[Row] = []
    base = cases[0][3]
    for case, label, p, a in cases:
        if not a.complete:
            continue
        if case != "base" and abs(a.npv - base.npv) < NEAR_BASE_EUR:
            continue
        total = 0.0
        paid: int | None = None
        points: list[tuple[int, float, float, float]] = []
        for i, flow in enumerate(a.flows):
            discounted = flow / (1 + p["fin"]["wacc"]) ** i
            total += discounted
            if paid is None and i > 0 and total >= 0:
                paid = build_year(p) + i
            points.append((build_year(p) + i, flow, discounted, total))
        end = "not paid back" if paid is None else f"paid back in {paid}"
        text = f"{label}: {a.npv / MILLION:.1f} EUR million, {end}"
        rows.extend(
            {
                "case": case,
                "case_label": text,
                "year": year,
                "cash_flow_eur_m": flow / MILLION,
                "discounted_eur_m": discounted / MILLION,
                "running_total_eur_m": running / MILLION,
            }
            for year, flow, discounted, running in points
        )
    return rows


def steam_cost_rows(p: Params, series: Series) -> list[Row]:
    """Return unit cost by route and part, the other carbon view, two efficiencies."""
    hold = p["prices"]["hold_last_years"]
    years = [y for y in p["unit_cost_years"] if bracket(series, y, hold)]
    carbon_label, carbon_over = alts(p)[0][1:]
    carbon_label = carbon_label[0].lower() + carbon_label[1:]
    views = (
        (p, "gas", "gas", ROUTE_LABELS["gas"]),
        (p, "hp", "hp", ROUTE_LABELS["hp"]),
        (p, "eb", "eb", ROUTE_LABELS["eb"]),
        (apply_case(p, {"cop": COP_LOW}), "hp", "hp_cop_low", "Heat pump, COP 1.8"),
        (apply_case(p, {"cop": COP_HIGH}), "hp", "hp_cop_high", "Heat pump, COP 3.0"),
        (
            apply_case(p, carbon_over),
            "gas",
            "gas_carbon_alt",
            f"Gas boiler, {carbon_label}",
        ),
    )
    rows: list[Row] = []
    for q, source, route, label in views:
        costs = route_costs(q, series, years)
        rows.extend(
            {
                "year": year,
                "route": route,
                "route_label": label,
                "component": COMPONENT_LABELS[part],
                "eur_per_mwh": value,
            }
            for year in years
            for part, value in costs[year].get(source, {}).items()
        )
    return sorted(rows, key=lambda row: cast("int", row["year"]))


def options_rows(appraisals: Mapping[str, Appraisal], p: Params) -> list[Row]:
    """Every option but the reference, side by side."""
    return [
        {
            "option": key,
            "option_label": p["options"][key]["label"],
            "capex_net_eur_m": a.capex.net / MILLION,
            "npv_eur_m": a.npv / MILLION,
            "irr": a.irr,
            "payback_years": a.payback,
            "electrified_share": a.electrified_share,
            "co2_avoided_kt": a.co2_avoided / 1000,
        }
        for key, a in appraisals.items()
    ]


def sensitivity_rows(series: Series, p: Params, base: Appraisal) -> list[Row]:
    """One assumption changed at a time, widest spread first."""
    if not base.complete:
        return []
    levers = []
    for lever, low_over, low_label, high_over, high_label in LEVERS:
        low = appraise(series, apply_case(p, low_over), base.option).npv
        high = appraise(series, apply_case(p, high_over), base.option).npv
        levers.append((lever, (("low", low_label, low), ("high", high_label, high))))
    levers.sort(key=lambda item: -abs(item[1][1][2] - item[1][0][2]))
    return [
        {
            "lever": lever,
            "side": side,
            "label": label,
            "npv_eur_m": npv / MILLION,
            "delta_eur_m": (npv - base.npv) / MILLION,
            "base_npv_eur_m": base.npv / MILLION,
        }
        for lever, sides in levers
        for side, label, npv in sides
    ]


def price_outlook_rows(all_series: Mapping[SeriesKey, Series]) -> list[Row]:
    """Return the yearly mean electricity price of every run in the tables."""
    return [
        {
            "run": run,
            "weather_year": weather,
            "model_year": year,
            "electricity_mean": float(np.average(pr.el, weights=pr.hours)),
        }
        for (run, weather), series in all_series.items()
        for year, pr in sorted(series.items())
    ]


def carbon_price_rows(series: Series, p: Params) -> list[Row]:
    """Return the run's carbon price, the market path and what is paid if it differs."""
    market = apply_case(p, {"carbon": "market"})
    rows: list[Row] = []
    for year, pr in sorted(series.items()):
        views = [("Model run", pr.co2), ("Market path", carbon_price(pr, market, year))]
        if p["carbon"]["mode"] == "cap":
            views.append(("Paid by the site", carbon_price(pr, p, year)))
        rows.extend({"year": year, "view": view, "eur_per_t": v} for view, v in views)
    return rows


def runs_used_rows(
    all_series: Mapping[SeriesKey, Series],
    dropped: Sequence[tuple[str, str, int, str]],
    base: SeriesKey,
) -> list[Row]:
    """Which run and model year went into what."""
    used = [
        (run, weather, year, "appraised" if (run, weather) == base else "compared")
        for (run, weather), series in all_series.items()
        for year in sorted(series)
    ]
    return [
        {"run": run, "weather_year": weather, "model_year": year, "status": status}
        for run, weather, year, status in [*used, *dropped]
    ]


def not_shown_rows(series: Series, p: Params, cx: Capex) -> list[Row]:
    """Return what the result tables do not show and the reader should hear."""
    site = p["site"]
    market = apply_case(p, {"carbon": "market"})
    top_year, top = max(
        ((year, float(np.max(pr.el))) for year, pr in series.items()),
        key=lambda item: item[1],
    )
    step = float(np.median(series[top_year].hours))
    gas = [pr.gas for pr in series.values()]
    gap_year = max(
        series, key=lambda y: abs(series[y].co2 - carbon_price(series[y], market, y))
    )
    model, path = series[gap_year].co2, carbon_price(series[gap_year], market, gap_year)
    draw = cx.add_mw + site["grid_headroom_mw"] if cx.add_mw > 0 else None
    drawn = "within the spare" if draw is None else f"{draw:.1f} MW against the spare"
    return [
        {
            "item": "Peak draw against the spare grid connection",
            "value": f"{drawn} {site['grid_headroom_mw']:g} MW",
            "note": (
                f"{cx.add_mw:.1f} MW of new connection capacity is paid once at "
                f"{p['el']['bkz']:g} EUR/kW; the time to get it is not counted."
            ),
        },
        {
            "item": "Highest step price",
            "value": f"{top:.1f} EUR/MWh in {top_year}",
            "note": (
                f"A unit that never switches off pays it. Steps of {step:g} hours "
                "say little about how often such prices occur."
            ),
        },
        {
            "item": "Gas price range",
            "value": f"{min(gas):.1f} to {max(gas):.1f} EUR/MWh",
            "note": "One value per model year, flat through the year: no market curve.",
        },
        {
            "item": "Model against market carbon price",
            "value": f"{model:.0f} against {path:.0f} EUR/t in {gap_year}",
            "note": (
                "The run's carbon price is what its emissions limit makes a tonne "
                "worth, not a forecast. The market path keeps the run's electricity "
                "prices, which belong to the run's own carbon price."
            ),
        },
    ]


def build_tables(
    all_series: Mapping[SeriesKey, Series],
    dropped: Sequence[tuple[str, str, int, str]],
    base: SeriesKey,
    p: Params,
) -> dict[str, list[Row]]:
    """Every table of OUTPUTS for the option `p["option"]` on the series `base`."""
    series, lead = all_series[base], p["option"]
    appraisals = {
        key: appraise(series, p, key) for key in p["options"] if key != REFERENCE
    }
    cases = [("base", "Base case", p, appraisals[lead])]
    for case, label, over in alts(p):
        q = apply_case(p, over)
        cases.append((case, label, q, appraise(series, q, lead)))
    summary = [_summary_row("base", base, a, p) for a in appraisals.values()]
    summary += [_summary_row(case, base, a, q) for case, _, q, a in cases[1:]]
    summary += [
        _summary_row("base", key, appraise(other, p, lead), p)
        for key, other in all_series.items()
        if key != base
    ]
    market = cases[1][3] if p["carbon"]["mode"] == "model" else None
    return {
        "summary.csv": summary,
        "verdict.csv": verdict_rows(appraisals[lead], market, p),
        "cash_flow.csv": cash_flow_rows(cases),
        "steam_cost.csv": steam_cost_rows(p, series),
        "options.csv": options_rows(appraisals, p),
        "sensitivity.csv": sensitivity_rows(series, p, appraisals[lead]),
        "price_outlook.csv": price_outlook_rows(all_series),
        "carbon_price.csv": carbon_price_rows(series, p),
        "runs_used.csv": runs_used_rows(all_series, dropped, base),
        "not_shown.csv": not_shown_rows(series, p, appraisals[lead].capex),
    }


def _cell(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else ""
    return value


def write_tables(out: Path, tables: Mapping[str, Sequence[Row]]) -> list[Path]:
    """Write every file of OUTPUTS under `out` with exactly its declared columns."""
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, columns in OUTPUTS.items():
        path = out / name
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for row in tables.get(name, ()):
                writer.writerow({key: _cell(value) for key, value in row.items()})
        paths.append(path)
    return paths


def main(argv: Sequence[str] | None = None) -> int:
    """Read the quantity tables and the inputs, write the result tables."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--quantities", type=Path, required=True, help="folder of the quantity tables"
    )
    parser.add_argument(
        "--inputs", type=Path, required=True, help="JSON file laid over defaults()"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="folder for the result tables"
    )
    parser.add_argument(
        "--run",
        default=None,
        help="run to appraise on (default: the longest series, shortest name)",
    )
    args = parser.parse_args(argv)
    try:
        p = read_inputs(args.inputs)
        all_series, dropped = load_series(args.quantities)
        base = pick_base(all_series, args.run)
        tables = build_tables(all_series, dropped, base, p)
        paths = write_tables(args.out, tables)
    except (OSError, ValueError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"{p['options'][p['option']]['label']} on {base[0]} (weather {base[1]})")
    for row in tables["verdict.csv"]:
        print(f"  {row['metric']}: {_cell(row['value'])} {row['unit']} ({row['note']})")
    for path in paths:
        print(f"wrote {path} ({len(tables[path.name])} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
