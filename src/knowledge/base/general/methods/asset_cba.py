"""Cost-benefit comparison of solved runs: what one asset is worth to the system.

Each case is a solved run that differs from the reference run by the asset: put in
(the case has it, the reference not) or taken out (the reference has it, the case
not). The comparison reads only quantity tables, never a network, so any two or more
solved runs in the project can be compared; when they differ by more than the asset,
the comparison still runs and says so first.

Every figure is for one model year (horizon). Runs with several are compared year by
year, over the years both runs hold; two runs with one year each are compared even when
the years differ.

    python analysis/asset_cba.py --quantities analysis/quantities \
        --inputs analysis/inputs.json --out analysis/results [--check-only]

Reads the quantity tables named in QUANTITIES (`<id>.csv` with the columns run,
weather_year, horizon and then the quantity's own, the last being value) and the
inputs file, and writes the tables named in OUTPUTS. `--check-only` stops after
comparability.csv. The inputs file is JSON:

    {"reference": "nwe-power-50",            # run name as in the tables
     "cases": ["nwe-power-50-link"],         # default: every other run
     "asset": {"components": ["USER_DE_GB"], # names of the asset's components
               "annual_cost": null,          # EUR/a, or capex + lifetime + rate:
               "capex": 1.2e9, "lifetime": 40, "discount_rate": 0.04},
     "direction": {"nwe-power-50-link": "put-in"}}   # default: inferred

Sign convention: every benefit is positive when having the asset is better for the
system: lower system cost, lower emissions, less curtailment. The asset's own
annualised capital cost is taken out of the system cost of the run that holds it, so
the system-cost benefit is gross of the asset and compares with its cost directly.
Money in EUR/a of the runs' price base, energy in MWh/a, emissions in t/a.
"""

import argparse
import csv
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

INPUTS: dict[str, str] = {
    "reference": "reference: the run every case is compared with, by its run name.",
    "cases": "cases: the runs to compare with it; every other run when left out.",
    "asset": (
        "asset.components: the names of the asset's components (a link, a plant); "
        "asset.annual_cost in EUR/a, or asset.capex (EUR), asset.lifetime (years) "
        "and asset.discount_rate (share, 0.04 for 4 %)."
    ),
    "direction": (
        "direction.<case>: put-in when the case holds the asset, taken-out when the "
        "reference does; inferred from where the components are when left out."
    ),
}

QUANTITIES: tuple[str, ...] = (
    "run-frame",
    "components",
    "system-cost",
    "co2-emissions",
    "curtailment",
    "link-flows",
    "electricity-price",
)

OUTPUTS: dict[str, tuple[str, ...]] = {
    "comparability.csv": (
        "case",
        "horizon",
        "aspect",
        "level",
        "reference",
        "case_value",
        "note",
    ),
    "cba_summary.csv": (
        "case",
        "horizon",
        "direction",
        "metric",
        "value",
        "unit",
        "note",
    ),
    "cba_by_country.csv": (
        "case",
        "horizon",
        "country",
        "price_reference",
        "price_case",
        "price_change",
    ),
}

PREFIX = ("run", "weather_year", "horizon")
LOAD_TOLERANCE = 0.001  # a share of the reference's load
COST_TOLERANCE = 0.01  # EUR/MWh
EXACT = 1e-9
HOURS_PER_YEAR = 8760.0
SHOWN = 10  # component names listed per direction

Rows = list[dict[str, str]]


def read_table(folder: Path, quantity: str) -> Rows:
    """Return the rows of one quantity table, empty when the file is missing."""
    path = folder / f"{quantity}.csv"
    if not path.exists():
        return []
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def by_run(rows: Rows) -> dict[str, Rows]:
    """Rows grouped by run name."""
    out: dict[str, Rows] = {}
    for row in rows:
        out.setdefault(row["run"], []).append(row)
    return out


def annual_cost(asset: Mapping[str, Any]) -> float | None:
    """Return the asset's annual cost: given, or the annuity of its capex."""
    if asset.get("annual_cost") is not None:
        return float(asset["annual_cost"])
    capex = asset.get("capex")
    if capex is None:
        return None
    life = float(asset.get("lifetime") or 0)
    rate = float(asset.get("discount_rate") or 0)
    if life <= 0:
        msg = "asset.lifetime must be positive when asset.capex is given"
        raise ValueError(msg)
    factor = 1 / life if rate == 0 else rate / (1 - (1 + rate) ** -life)
    return float(capex) * factor


# --- comparability -----------------------------------------------------------------


def _frame(rows: Rows) -> dict[tuple[str, str], tuple[str, float]]:
    """{(aspect, key): (detail, value)}; key is the detail for keyed aspects."""
    keyed = {"load", "marginal-cost", "global-constraint"}
    out: dict[tuple[str, str], tuple[str, float]] = {}
    for row in rows:
        key = row["detail"] if row["aspect"] in keyed else ""
        out[(row["aspect"], key)] = (row["detail"], float(row["value"]))
    return out


def _row(
    case: str, aspect: str, level: str, ref: object, val: object, note: str
) -> dict[str, Any]:
    return {
        "case": case,
        "aspect": aspect,
        "level": level,
        "reference": ref,
        "case_value": val,
        "note": note,
    }


def compare_frames(case: str, ref_rows: Rows, case_rows: Rows) -> list[dict[str, Any]]:
    """One row per aspect of the run frame: ok when equal, warn when not."""
    ref, other = _frame(ref_rows), _frame(case_rows)
    rows: list[dict[str, Any]] = []
    for key in sorted(set(ref) | set(other)):
        aspect = key[0] if not key[1] else f"{key[0]}: {key[1]}"
        a, b = ref.get(key), other.get(key)
        if a is None or b is None:
            rows.append(
                _row(case, aspect, "warn", a and a[1], b and b[1], "only in one run")
            )
            continue
        if key[0] == "load":
            change = (b[1] - a[1]) / a[1] if a[1] else 0.0
            same = abs(change) <= LOAD_TOLERANCE
            note = "" if same else f"load differs by {change:+.1%}"
        elif key[0] in ("ac-buses", "countries", "losses", "solver", "sector"):
            same = a == b
            note = (
                ""
                if same
                else {
                    "ac-buses": "different regions",
                    "countries": "different countries",
                    "losses": "different loss option",
                    "solver": "different solver",
                    "sector": "different sector coupling",
                }[key[0]]
            )
        elif key[0] == "marginal-cost":
            same = abs(b[1] - a[1]) <= COST_TOLERANCE
            note = "" if same else "different fuel or carbon prices"
        elif key[0] == "global-constraint":
            same = abs(b[1] - a[1]) <= 1e-6 * max(1.0, abs(a[1]))
            note = "" if same else "a different cap or limit"
        else:
            same = abs(b[1] - a[1]) <= EXACT
            note = "" if same else "different time steps"
        shown_a = (
            a[0]
            if key[0] in ("ac-buses", "countries", "losses", "solver", "sector")
            else a[1]
        )
        shown_b = (
            b[0]
            if key[0] in ("ac-buses", "countries", "losses", "solver", "sector")
            else b[1]
        )
        rows.append(
            _row(case, aspect, "ok" if same else "warn", shown_a, shown_b, note)
        )
    return rows


def compare_components(
    case: str, ref_rows: Rows, case_rows: Rows, asset: Sequence[str]
) -> list[dict[str, Any]]:
    """Components in one run only, beyond the asset: a warn row per component type."""
    names_ref = {(r["component"], r["name"]) for r in ref_rows}
    names_case = {(r["component"], r["name"]) for r in case_rows}
    rows = []
    for kind in sorted({k for k, _ in names_ref | names_case}):
        gone = sorted(
            n for k, n in names_ref - names_case if k == kind and n not in asset
        )
        added = sorted(
            n for k, n in names_case - names_ref if k == kind and n not in asset
        )
        if gone or added:
            note = (
                f"{len(added)} added ({', '.join(added[:SHOWN])}), "
                f"{len(gone)} gone ({', '.join(gone[:SHOWN])}) beyond the asset"
            )
            rows.append(
                _row(case, f"components: {kind}", "warn", len(gone), len(added), note)
            )
    if not rows:
        rows.append(
            _row(case, "components", "ok", "", "", "no difference beyond the asset")
        )
    return rows


# --- benefits ----------------------------------------------------------------------


def _sum(rows: Rows, **match: str) -> float:
    return sum(
        float(r["value"]) for r in rows if all(r.get(k) == v for k, v in match.items())
    )


def infer_direction(asset: Sequence[str], ref: Rows, case: Rows) -> str:
    """put-in when the case holds the asset, taken-out when the reference does."""
    in_ref = any(r["name"] in asset for r in ref)
    in_case = any(r["name"] in asset for r in case)
    if in_case and not in_ref:
        return "put-in"
    if in_ref and not in_case:
        return "taken-out"
    return "put-in"


def asset_capex(components: Rows, asset: Sequence[str]) -> float:
    """Return the asset's own annualised capital cost in the run holding it, EUR/a."""
    return sum(
        float(r.get("capital_cost") or 0) * float(r["value"])
        for r in components
        if r["name"] in asset
    )


def summarise(
    case: str,
    direction: str,
    tables: Mapping[str, Mapping[str, Rows]],
    reference: str,
    asset: Mapping[str, Any],
    *,
    is_link: bool,
) -> list[dict[str, Any]]:
    """Return the summary rows of one case against the reference.

    `is_link` says whether link-flows holds the asset in any model year of the two runs.
    """
    with_run, without = (
        (case, reference) if direction == "put-in" else (reference, case)
    )
    rows: list[dict[str, Any]] = []

    def add(metric: str, value: float | None, unit: str, note: str = "") -> None:
        rows.append(
            {
                "case": case,
                "direction": direction,
                "metric": metric,
                "value": "" if value is None else round(value, 2),
                "unit": unit,
                "note": note,
            }
        )

    cost = tables["system-cost"]
    for part in ("capex", "opex"):
        saved = _sum(cost.get(without, []), cost=part) - _sum(
            cost.get(with_run, []), cost=part
        )
        add(f"system_cost_saving_{part}", saved, "EUR/a", "without minus with")
    names = list(asset.get("components") or [])
    own = asset_capex(tables["components"].get(with_run, []), names)
    net_of_asset = _sum(cost.get(without, [])) - _sum(cost.get(with_run, []))
    total = net_of_asset + own
    add(
        "asset_capex_in_model",
        own,
        "EUR/a",
        "capital cost x capacity of the asset's components in the run that holds it",
    )
    add(
        "system_cost_saving",
        total,
        "EUR/a",
        "without minus with, the asset's own capital cost added back: compare it "
        "with its cost",
    )
    add(
        "system_cost_saving_net",
        net_of_asset,
        "EUR/a",
        "without minus with, the asset as the model costs it",
    )
    co2 = tables["co2-emissions"]
    if co2.get(without) or co2.get(with_run):
        add(
            "co2_reduction",
            _sum(co2.get(without, [])) - _sum(co2.get(with_run, [])),
            "t/a",
        )
    curt = tables["curtailment"]
    if curt.get(without) or curt.get(with_run):
        add(
            "curtailment_reduction",
            _sum(curt.get(without, [])) - _sum(curt.get(with_run, [])),
            "MWh/a",
        )
    flows = [r for r in tables["link-flows"].get(with_run, []) if r["link"] in names]
    if flows:

        def flow(q: str) -> float:
            return _sum(flows, quantity=q)

        size = flow("p_nom_mw")
        forward, backward = flow("forward_mwh"), flow("backward_mwh")
        add("link_p_nom", size, "MW")
        add("link_forward", forward, "MWh/a", "bus0 to bus1")
        add("link_backward", backward, "MWh/a", "bus1 to bus0")
        if size > 0:
            add(
                "link_utilisation",
                (forward + backward) / (size * HOURS_PER_YEAR),
                "share",
            )
        add("link_hours_at_limit", flow("hours_at_limit"), "h/a")
        add(
            "congestion_rent",
            flow("congestion_rent_eur"),
            "EUR/a",
            "price gap times flow",
        )
    elif names:
        add(
            "link_flows",
            None,
            "",
            "the asset is not in the run in this model year"
            if is_link
            else "the asset is no link of the link-flows table: name its links with "
            "--arg links=...",
        )
    yearly = annual_cost(asset)
    if yearly is not None:
        add("asset_annual_cost", yearly, "EUR/a")
        add(
            "net_benefit",
            total - yearly,
            "EUR/a",
            "system cost saving minus the asset's annual cost",
        )
        add("benefit_cost_ratio", total / yearly if yearly else None, "")
    return rows


def by_country(
    case: str, prices: Mapping[str, Rows], reference: str
) -> list[dict[str, Any]]:
    """Mean electricity price by country (over its buses), case against reference."""

    def means(rows: Rows) -> dict[str, float]:
        acc: dict[str, list[float]] = {}
        for r in rows:
            acc.setdefault(r["country"], []).append(float(r["value"]))
        return {c: sum(v) / len(v) for c, v in acc.items()}

    a, b = means(prices.get(reference, [])), means(prices.get(case, []))
    return [
        {
            "case": case,
            "country": c,
            "price_reference": round(a[c], 2) if c in a else "",
            "price_case": round(b[c], 2) if c in b else "",
            "price_change": round(b[c] - a[c], 2) if c in a and c in b else "",
        }
        for c in sorted(set(a) | set(b))
    ]


# --- the program -------------------------------------------------------------------


def write_table(out: Path, name: str, rows: Sequence[Mapping[str, Any]]) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / name
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(OUTPUTS[name]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def _values(rows: Rows, column: str) -> list[str]:
    return sorted({r[column] for r in rows})


def pair_horizons(ref: Sequence[str], case: Sequence[str]) -> list[tuple[str, str]]:
    """Return the (reference, case) model years to compare, empty when none match."""
    shared = sorted(set(ref) & set(case))
    if shared:
        return [(h, h) for h in shared]
    if len(ref) == len(case) == 1:
        return [(ref[0], case[0])]
    return []


def compare_horizons(
    case: str, ref: Sequence[str], other: Sequence[str]
) -> dict[str, Any]:
    """Return the comparability row on the model years the two runs hold."""
    if ref == other:
        level, note = "ok", ""
    elif pair_horizons(ref, other):
        level, note = "warn", "different model years"
    else:
        level, note = "warn", "no shared model year"
    return _row(case, "horizon", level, " ".join(ref), " ".join(other), note)


def compare_weather_years(
    case: str, ref_rows: Rows, case_rows: Rows
) -> list[dict[str, Any]]:
    """Return a warn row when a run holds several weather years, else nothing."""
    ref, other = _values(ref_rows, "weather_year"), _values(case_rows, "weather_year")
    if len(ref) <= 1 and len(other) <= 1:
        return []
    note = "several weather years in one run"
    return [_row(case, "weather-year", "warn", " ".join(ref), " ".join(other), note)]


def _at(horizon: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{**row, "horizon": horizon} for row in rows]


def compare(
    folder: Path, inputs: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the three tables: comparability, summary, by country."""
    tables = {q: by_run(read_table(folder, q)) for q in QUANTITIES}
    runs = sorted(tables["run-frame"])
    reference = inputs.get("reference")
    if reference not in runs:
        msg = (
            f"reference {reference!r} is not in run-frame.csv (runs: {', '.join(runs)})"
        )
        raise ValueError(msg)
    cases = list(inputs.get("cases") or [r for r in runs if r != reference])
    missing = [c for c in cases if c not in runs]
    if missing:
        msg = f"cases not in run-frame.csv: {', '.join(missing)}"
        raise ValueError(msg)
    asset = dict(inputs.get("asset") or {})
    names = list(asset.get("components") or [])
    directions = dict(inputs.get("direction") or {})
    checks: list[dict[str, Any]] = []
    summary: list[dict[str, Any]] = []
    countries: list[dict[str, Any]] = []
    comps = tables["components"]
    for case in cases:
        # Per case, not per horizon: an asset built later is in neither run early on.
        direction = directions.get(case) or infer_direction(
            names, comps.get(reference, []), comps.get(case, [])
        )
        is_link = any(
            r["link"] in names
            for run in (reference, case)
            for r in tables["link-flows"].get(run, [])
        )
        ref_years = _values(tables["run-frame"][reference], "horizon")
        case_years = _values(tables["run-frame"][case], "horizon")
        checks += _at("", [compare_horizons(case, ref_years, case_years)])
        for ref_year, year in pair_horizons(ref_years, case_years):
            cut = {
                quantity: {
                    run: [r for r in by_name.get(run, []) if r["horizon"] == h]
                    for run, h in ((reference, ref_year), (case, year))
                }
                for quantity, by_name in tables.items()
            }
            frame, parts = cut["run-frame"], cut["components"]
            found = [
                *compare_weather_years(case, frame[reference], frame[case]),
                *compare_frames(case, frame[reference], frame[case]),
                *compare_components(case, parts[reference], parts[case], names),
            ]
            checks += _at(year, found)
            summary += _at(
                year,
                summarise(case, direction, cut, reference, asset, is_link=is_link),
            )
            countries += _at(
                year, by_country(case, cut["electricity-price"], reference)
            )
    return checks, summary, countries


def main(argv: Sequence[str] | None = None) -> int:
    """Run the comparison; print the warnings first."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--quantities", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check-only", action="store_true")
    options = parser.parse_args(argv)
    inputs = json.loads(options.inputs.read_text())
    checks, summary, countries = compare(options.quantities, inputs)
    warns = [c for c in checks if c["level"] == "warn"]
    print(f"comparability: {len(warns)} warning(s)")
    for c in warns:
        print(
            f"  WARN {' '.join(filter(None, (c['case'], c['horizon'], c['aspect'])))}: "
            f"{c['note']} "
            f"({c['reference']} -> {c['case_value']})"
        )
    print(f"wrote {write_table(options.out, 'comparability.csv', checks)}")
    if options.check_only:
        return 0
    print(f"wrote {write_table(options.out, 'cba_summary.csv', summary)}")
    print(f"wrote {write_table(options.out, 'cba_by_country.csv', countries)}")
    for row in summary:
        print(
            f"  {row['case']} {row['horizon']} {row['metric']}: "
            f"{row['value']} {row['unit']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
