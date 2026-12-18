"""`outputs` agrees with a row probe of every output view on the shared records."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pypsa
import pytest

from tests.recordstats.fixtures import (
    COMPARE_FIXTURES,
    FOCUSED_FIXTURES,
    LARGE_FIXTURES,
    SMALL_FIXTURES,
    FixtureStore,
    group_of,
)

if TYPE_CHECKING:
    from recordstats.reader import RecordReader

# The sector, large and compare members carry multi-port links.
FIXTURES = (
    *SMALL_FIXTURES,
    *LARGE_FIXTURES,
    *FOCUSED_FIXTURES,
    "sector_coupled",
    *COMPARE_FIXTURES,
)


def _candidates(reader: RecordReader) -> set[str]:
    """Every pypsa output column of the record's types, a `p{k}` per port included."""
    network = pypsa.Network()
    names: set[str] = set()
    for ctype in reader.components:
        try:
            defaults = network.components[ctype].defaults
        except KeyError:
            continue
        names.update(defaults.index[defaults.status.str.startswith("Output")])
    for ctype in reader.connected:
        ports = reader.connections(ctype)["order_key"].dropna().unique()
        names.update(f"p{int(port)}" for port in ports)
    return names


def _probed(reader: RecordReader) -> frozenset[str]:
    """The output attributes whose view holds at least one row."""
    return frozenset(
        name
        for name in _candidates(reader)
        if not reader.query(f"SELECT 1 FROM {reader.output_view(name)} LIMIT 1").empty
    )


@pytest.mark.parametrize(
    "fixture", [pytest.param(name, marks=group_of(name)) for name in FIXTURES]
)
def test_outputs_match_the_row_probe(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    for member in stats_fixtures.get(fixture).members:
        reader = stats_fixtures.reader(member)
        assert reader.outputs == _probed(reader)
