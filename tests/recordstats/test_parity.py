"""The engine against pypsa's `n.statistics`, one case at a time."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats.errors import StatisticsQueryError
from recordstats.groupers import GROUPERS
from recordstats.query import StatisticsQuery
from recordstats.vocabulary import StatisticsFilters
from tests.recordstats.cases import PROFILES, Case, case_params
from tests.recordstats.divergences import registered
from tests.recordstats.oracle import parity_failure, pypsa_statistics

if TYPE_CHECKING:
    from tests.recordstats.fixtures import Fixture, FixtureStore


@pytest.mark.parametrize("case", case_params())
def test_parity(case: Case, stats_fixtures: FixtureStore) -> None:
    fixture = stats_fixtures.get(case.fixture)
    options = case.query(fixture)
    if registered(case.metric, case.fixture, options) is not None:
        pytest.skip("registered divergence, held by test_divergences")
    extension = PROFILES[case.metric].extension
    try:
        query = StatisticsQuery(
            metric=case.metric, networks=fixture.networks, **options
        )
    except StatisticsQueryError:
        if extension:
            return
        # Refused at construction: pypsa must refuse the same request. The
        # unvalidated query only carries the options over to pypsa's kwargs.
        # The filters are validated alone, so they reach pypsa as a model: an
        # AttributeError on a raw dict would otherwise pass for a refusal.
        shaped = dict(options)
        if "filters" in shaped:
            shaped["filters"] = StatisticsFilters.model_validate(shaped["filters"])
        raw = StatisticsQuery.model_construct(
            metric=case.metric, networks=fixture.networks, **shaped
        )
        with pytest.raises(Exception):  # noqa: PT011 - any pypsa refusal agrees
            pypsa_statistics(raw, fixture)
        return
    if extension:
        # No pypsa answer to compare: the case holds when the engine runs it,
        # or refuses a grouping the network's buses carry no column for.
        missing = _missing_bus_column(query, fixture, stats_fixtures)
        if missing is not None:
            with pytest.raises(
                StatisticsQueryError, match=f"buses carry no '{missing}' column"
            ):
                stats_fixtures.compute(query, fixture)
            return
        stats_fixtures.compute(query, fixture)
        return
    try:
        expected = stats_fixtures.oracle(query, fixture)
    except Exception:  # noqa: BLE001 - pypsa raising is the expectation, below
        with pytest.raises(StatisticsQueryError):
            stats_fixtures.compute(query, fixture)
        return
    ours = stats_fixtures.compute(query, fixture)
    failure = parity_failure(ours, expected)
    assert failure is None, failure


def _missing_bus_column(
    query: StatisticsQuery, fixture: Fixture, stats_fixtures: FixtureStore
) -> str | None:
    """The bus column `query.groupby` needs and the fixture lacks, if any.

    The engine's `check_bus_columns` refuses such a grouping by design.
    """
    if not query.groupby:
        return None
    columns = stats_fixtures.reader(fixture.members[0]).static_columns("Bus")
    for name in query.groupby:
        needed = GROUPERS[name].bus_column
        if needed is not None and needed not in columns:
            return needed
    return None
