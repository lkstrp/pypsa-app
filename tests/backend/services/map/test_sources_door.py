"""The record door's manifest specs and static column schema.

`RecordReader.attribute_specs`/`static_columns` run directly against a record in a
temp directory, with no HTTP and no app/DB fixtures. A hand-built network is written
with `write_network_record`, as in `tests/support/networks.py`, but kept local since
nothing here needs a `Network` row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats import (
    ComponentNotFoundError,
    open_record,
)

if TYPE_CHECKING:
    from pathlib import Path


# --- record-door section: manifest specs and static column schema ---------


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("map_records")


@pytest.mark.parametrize(
    ("attribute", "expected"),
    [
        pytest.param(
            "p_nom",
            {
                "dtype": "DOUBLE",
                "default": 0.0,
                "unit": "MW",
                "time_varying": False,
                "connection": False,
            },
            id="static-reports-unit-default-and-time-varying",
        ),
        pytest.param("p_max_pu", {"time_varying": True}, id="time-varying-flagged"),
        pytest.param(
            "efficiency", {"connection": True}, id="connection-scoped-flagged"
        ),
        # `efficiency` is VARCHAR in the registry, so dtype must read DOUBLE.
        pytest.param(
            "efficiency", {"dtype": "DOUBLE"}, id="varying-dtype-is-the-long-views"
        ),
    ],
)
def test_a_manifest_attribute_reports_its_spec(
    record_path: Path, attribute: str, expected: dict[str, object]
) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert {key: specs[attribute][key] for key in expected} == expected


def test_a_custom_column_is_static_and_a_declared_attribute(
    record_path: Path,
) -> None:
    """The record format grants a custom column to its type like any other."""
    with open_record(record_path) as reader:
        columns = reader.static_columns("Bus")
        specs = reader.attribute_specs("Bus")

    assert columns["country"] == "VARCHAR"
    assert specs["country"]["dtype"] == "VARCHAR"
    assert specs["country"]["time_varying"] is False


def test_static_columns_excludes_bookkeeping_columns(record_path: Path) -> None:
    with open_record(record_path) as reader:
        columns = reader.static_columns("Bus")

    assert "name" not in columns
    assert "scenario" not in columns
    assert "order_key" not in columns
    assert columns["v_nom"] == "DOUBLE"


def test_an_undeclared_type_has_no_specs_and_no_static_columns(
    record_path: Path,
) -> None:
    with open_record(record_path) as reader:
        assert reader.attribute_specs("StorageUnit") == {}
        with pytest.raises(ComponentNotFoundError):
            reader.static_columns("StorageUnit")
