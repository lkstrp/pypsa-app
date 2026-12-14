"""The server's carrier names follow the client's table."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pypsa_app.backend.services.charts.display_names import TABLE, display_name

CLIENT = Path(__file__).parents[4] / "frontend/app/src/lib/registry/carrier-names.json"


def test_the_table_is_the_clients() -> None:
    assert json.loads(TABLE.read_text()) == json.loads(CLIENT.read_text())


@pytest.mark.parametrize(
    "example", json.loads(CLIENT.read_text())["examples"], ids=lambda e: e["name"]
)
def test_the_clients_examples(example: dict[str, str]) -> None:
    assert display_name(example["name"], example["dimension"]) == example["expected"]


def test_suffix_and_case() -> None:
    assert display_name("hydrogen-Carrier") == "Hydrogen"
    assert display_name("AC", "bus_carrier") == "Electricity"
    assert display_name("AC") == "AC"
    assert display_name("electricity distribution grid") == display_name(
        "low voltage", "bus_carrier"
    )
