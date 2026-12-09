"""A `bus_carrier` pattern over `MAX_PATTERN_LENGTH` is a validation error."""

from typing import Any

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.charts import (
    CapacityMapQuery,
    CompareQuery,
    SankeyQuery,
)
from recordstats import MAX_PATTERN_LENGTH, StatisticsFilters

LONG = "a" * (MAX_PATTERN_LENGTH + 1)
FIT = "a" * MAX_PATTERN_LENGTH


@pytest.mark.parametrize(
    "model", [StatisticsFilters, CapacityMapQuery, SankeyQuery, CompareQuery]
)
@pytest.mark.parametrize("wrap", [lambda s: s, lambda s: [s]])
def test_over_length_pattern_is_refused(model: Any, wrap: Any) -> None:
    if model in {CapacityMapQuery, SankeyQuery} and wrap(LONG) != LONG:
        pytest.skip("single-string field")
    assert model(bus_carrier=wrap(FIT)) is not None
    with pytest.raises(ValidationError, match="at most 256"):
        model(bus_carrier=wrap(LONG))
