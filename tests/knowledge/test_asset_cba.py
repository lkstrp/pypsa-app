"""The cost-benefit program over quantity tables: signs, warnings, any pair of runs."""

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from tests.support.knowledge import real_knowledge
from tests.support.scripts import load_script

SCRIPT = Path(__file__).parents[2] / "src/knowledge/base/general/methods/asset_cba.py"
cba = load_script(SCRIPT)
PREFIX = ("run", "weather_year", "horizon")
LINK = "USER_DE_GB"


def _frame(run: str, *, buses: str = "abc", load: float = 1e9, ccgt: float = 90.0):
    return [
        ("snapshots", "", 2920),
        ("hours", "", 8760),
        ("ac-buses", buses, 50),
        ("countries", "DE GB", 2),
        ("load", "electricity", load),
        ("marginal-cost", "generators CCGT", ccgt),
    ]


def _write(folder: Path, quantity: str, columns: list[str], rows: list[dict[str, Any]]):
    with (folder / f"{quantity}.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[*PREFIX, *columns])
        writer.writeheader()
        writer.writerows(rows)


def _tables(folder: Path, runs: dict[str, dict[str, Any]]) -> Path:
    """Quantity tables of `runs`: {name: {cost, link, buses, load, ccgt, extra}}."""
    frame, comps, cost, co2, curt, flows, price = [], [], [], [], [], [], []
    for run, spec in runs.items():
        head = {"run": run, "weather_year": 2013, "horizon": 2030}
        for aspect, detail, value in _frame(
            run,
            buses=spec.get("buses", "abc"),
            load=spec.get("load", 1e9),
            ccgt=spec.get("ccgt", 90.0),
        ):
            frame.append({**head, "aspect": aspect, "detail": detail, "value": value})
        names = ["DE0 0 onwind", "GB0 0 CCGT", *spec.get("extra", [])]
        comps.extend(
            {
                **head,
                "component": "generators",
                "name": name,
                "carrier": "x",
                "bus0": "",
                "bus1": "",
                "extendable": 1,
                "capital_cost": 0,
                "value": 1,
            }
            for name in names
        )
        if spec.get("link"):
            comps.append(
                {
                    **head,
                    "component": "links",
                    "name": LINK,
                    "carrier": "DC",
                    "bus0": "DE0 0",
                    "bus1": "GB0 0",
                    "extendable": 0,
                    "capital_cost": 50_000,
                    "value": 1400,
                }
            )
            for quantity, value in (
                ("p_nom_mw", 1400),
                ("forward_mwh", 4e6),
                ("backward_mwh", 2e6),
                ("hours_at_limit", 3000),
                ("price0", 60),
                ("price1", 80),
                ("congestion_rent_eur", 1.2e8),
            ):
                flows.append(
                    {
                        **head,
                        "link": LINK,
                        "bus0": "DE0 0",
                        "bus1": "GB0 0",
                        "quantity": quantity,
                        "value": value,
                    }
                )
        cost.append(
            {
                **head,
                "component": "generators",
                "carrier": "x",
                "cost": "capex",
                "value": spec["cost"][0],
            }
        )
        cost.append(
            {
                **head,
                "component": "generators",
                "carrier": "x",
                "cost": "opex",
                "value": spec["cost"][1],
            }
        )
        co2.append(
            {**head, "source": "fuel", "carrier": "CCGT", "value": spec.get("co2", 1e6)}
        )
        curt.append({**head, "carrier": "onwind", "value": spec.get("curt", 1e5)})
        price.append(
            {**head, "bus": "DE0 0", "country": "DE", "value": spec.get("price", 60)}
        )
    _write(folder, "run-frame", ["aspect", "detail", "value"], frame)
    _write(
        folder,
        "components",
        [
            "component",
            "name",
            "carrier",
            "bus0",
            "bus1",
            "extendable",
            "capital_cost",
            "value",
        ],
        comps,
    )
    _write(folder, "system-cost", ["component", "carrier", "cost", "value"], cost)
    _write(folder, "co2-emissions", ["source", "carrier", "value"], co2)
    _write(folder, "curtailment", ["carrier", "value"], curt)
    _write(folder, "link-flows", ["link", "bus0", "bus1", "quantity", "value"], flows)
    _write(folder, "electricity-price", ["bus", "country", "value"], price)
    return folder


def _metric(summary: list[dict[str, Any]], case: str, metric: str) -> float:
    return next(
        r["value"] for r in summary if r["case"] == case and r["metric"] == metric
    )


def test_the_script_declares_its_inputs_quantities_and_outputs() -> None:
    assert set(cba.OUTPUTS) == {
        "comparability.csv",
        "cba_summary.csv",
        "cba_by_country.csv",
    }
    knowledge = real_knowledge("pypsa-eur")
    recipes = {r.id for r in knowledge.recipes()}
    assert set(cba.QUANTITIES) <= recipes
    script = knowledge.method_script("single-asset-cba")
    assert script is not None
    assert script.quantities == cba.QUANTITIES


def test_put_in_counts_a_saving_as_a_benefit_with_the_asset_cost_added_back(
    tmp_path: Path,
) -> None:
    folder = _tables(
        tmp_path,
        {
            "ref": {"cost": (100e6, 900e6), "co2": 2e6, "curt": 3e5},
            "link": {"cost": (170e6, 780e6), "link": True, "co2": 1.5e6, "curt": 1e5},
        },
    )
    inputs = {"reference": "ref", "asset": {"components": [LINK], "annual_cost": 60e6}}

    checks, summary, _ = cba.compare(folder, inputs)

    assert _metric(summary, "link", "asset_capex_in_model") == 70e6
    assert _metric(summary, "link", "system_cost_saving_net") == 50e6
    assert _metric(summary, "link", "system_cost_saving") == 120e6
    assert _metric(summary, "link", "co2_reduction") == 0.5e6
    assert _metric(summary, "link", "curtailment_reduction") == 2e5
    assert _metric(summary, "link", "net_benefit") == 60e6
    assert _metric(summary, "link", "benefit_cost_ratio") == 2.0
    assert _metric(summary, "link", "link_forward") == 4e6
    assert summary[0]["direction"] == "put-in"
    assert [c for c in checks if c["level"] == "warn"] == []


def test_taken_out_is_inferred_and_keeps_the_sign(tmp_path: Path) -> None:
    folder = _tables(
        tmp_path,
        {
            "ref": {"cost": (170e6, 780e6), "link": True},
            "nolink": {"cost": (100e6, 900e6)},
        },
    )

    _, summary, _ = cba.compare(
        folder, {"reference": "ref", "asset": {"components": [LINK]}}
    )

    assert summary[0]["direction"] == "taken-out"
    assert _metric(summary, "nolink", "system_cost_saving") == 120e6


@pytest.mark.parametrize(
    ("spec", "aspect"),
    [
        ({"buses": "zzz"}, "ac-buses"),
        ({"load": 1.01e9}, "load: electricity"),
        ({"ccgt": 120.0}, "marginal-cost: generators CCGT"),
        ({"extra": ["FR0 0 nuclear"]}, "components: generators"),
    ],
)
def test_each_difference_beyond_the_asset_is_a_warning_not_a_refusal(
    tmp_path: Path, spec: dict[str, Any], aspect: str
) -> None:
    folder = _tables(
        tmp_path,
        {
            "ref": {"cost": (100e6, 900e6)},
            "case": {"cost": (100e6, 880e6), **spec},
        },
    )

    checks, summary, _ = cba.compare(folder, {"reference": "ref"})

    assert [c["aspect"] for c in checks if c["level"] == "warn"] == [aspect]
    assert _metric(summary, "case", "system_cost_saving") == 20e6


def test_check_only_writes_the_table_and_stops(tmp_path: Path) -> None:
    folder = _tables(
        tmp_path,
        {
            "ref": {"cost": (1, 2)},
            "case": {"cost": (1, 1), "buses": "other"},
        },
    )
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"reference": "ref"}))
    out = tmp_path / "out"

    assert (
        cba.main(
            [
                "--quantities",
                str(folder),
                "--inputs",
                str(inputs),
                "--out",
                str(out),
                "--check-only",
            ]
        )
        == 0
    )

    assert sorted(p.name for p in out.iterdir()) == ["comparability.csv"]


def test_an_unknown_reference_is_named(tmp_path: Path) -> None:
    folder = _tables(tmp_path, {"ref": {"cost": (1, 2)}})

    with pytest.raises(ValueError, match="reference 'nope'"):
        cba.compare(folder, {"reference": "nope"})


def test_the_asset_annuity_comes_from_capex_lifetime_and_rate() -> None:
    assert (
        cba.annual_cost({"capex": 1000.0, "lifetime": 10, "discount_rate": 0}) == 100.0
    )
    assert cba.annual_cost({"annual_cost": 5}) == 5.0
    assert cba.annual_cost({}) is None
