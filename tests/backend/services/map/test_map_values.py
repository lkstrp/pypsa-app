"""`network_source_values` serves statistics and attributes in one shape.

The statistic half is checked against the engine's own frame on the eur validator,
member for member. The refusals and the unsolved and non-timestamp edges run on
small hand-built records.
"""

# `result.values` is the response's `values` field, not a DataFrame's.
# ruff: noqa: PD011

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.map.carriers import (
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.map.catalog import (
    EXCLUDED_METRICS,
    metric_targets,
    statistic_entries,
    statistic_query,
)
from pypsa_app.backend.services.map.values import (
    _statistic,
    network_source_values,
    parse_source,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    METRICS,
    StatisticsQueryError,
    compute_statistics,
    open_record,
)
from tests.recordstats.fixtures import FixtureStore, group_of
from tests.support.networks import dispatch_network
from tests.support.record_copies import solved_dispatch_network, template

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pypsa_app.backend.schemas.network import MapTarget
    from recordstats import RecordReader


one_worker = pytest.mark.xdist_group("map_records")  # writes the records


@pytest.fixture
def record(stats_fixtures: FixtureStore) -> Path:
    """The eur validator's record, shared by every test, so only read it."""
    return stats_fixtures.get("eur_validator").records[0]


@pytest.fixture
def solved_record_path() -> Path:
    return template(solved_dispatch_network)[1]


def _listed(record: Path) -> list[tuple[MapTarget, str]]:
    with open_record(record) as reader:
        resolved = resolve_carrier(reader, "AC")
        assert resolved is not None
        return [
            (target, entry.name)
            for target in ("bus", "branch")
            for entry in statistic_entries(reader, target, resolved)
        ]


def _engine(
    record: Path,
    metric: str,
    target: MapTarget,
    *,
    step: str | None = None,
    start: Any = None,
    end: Any = None,
) -> tuple[pd.DataFrame, list[str]]:
    """The engine's frame collapsed and filtered by the map's rules, with its steps."""
    with open_record(record) as reader:
        query = statistic_query(
            metric,
            target,
            "AC",
            step=step,
            start=start,
            end=end,
            is_datetime=reader.snapshot_is_timestamp,
        )
        dropped = transmission_carriers(reader, "AC")
        drawn = reader.transmission_branches("AC")[["component", "name"]]
    frame = compute_statistics(query, [record]).frame
    keys = ["bus", "carrier"] if target == "bus" else ["component", "name"]
    if target == "bus":
        frame = frame[~frame["carrier"].isin(dropped)]
    else:
        frame = frame.merge(drawn.drop_duplicates(), on=["component", "name"])
    by = [*keys, *(["step"] if "step" in frame.columns else [])]
    agg = "sum" if METRICS[metric].additive else "mean"
    return frame.groupby(by)["value"].agg(agg).reset_index(), keys


def _assert_equals_engine(
    record: Path,
    metric: str,
    target: MapTarget,
    **window: Any,
) -> None:
    body = network_source_values(
        record,
        "AC",
        target,
        f"s:{metric}",
        **{"step": None, "start": None, "end": None, **window},
    )
    expected, keys = _engine(
        record, metric, target, **{k: v for k, v in window.items() if v is not None}
    )
    if target == "bus":
        assert body.carrier is not None
        assert body.component is None
        actual = list(zip(body.members, body.carrier, strict=True))
    else:
        assert body.component is not None
        assert body.carrier is None
        actual = list(zip(body.component, body.members, strict=True))
    assert actual == sorted(actual)
    assert set(actual) == set(zip(*(expected[k] for k in keys), strict=True))
    by_step = "step" in expected.columns
    engine_steps = sorted(expected["step"].unique()) if by_step else [None]
    if body.steps is None:
        assert len(body.values) == 1
    else:
        assert len(engine_steps) == len(body.steps.start) == len(body.values)
    lookup = {
        (*key, step): value
        for *key, step, value in (
            (*(row[k] for k in keys), row["step"] if by_step else None, row["value"])
            for _, row in expected.iterrows()
        )
    }
    for k, engine_step in enumerate(engine_steps):
        for member, value in zip(actual, body.values[k], strict=True):
            want = lookup.get((*member, engine_step), 0.0)
            if pd.isna(want):
                assert value is None, (metric, member)
            else:
                assert value == pytest.approx(want, rel=1e-9, abs=1e-6), (
                    metric,
                    member,
                )


PAIRS: list[tuple[MapTarget, str]] = [
    (target, metric)
    for target in ("bus", "branch")
    for metric in METRICS
    if metric not in EXCLUDED_METRICS and target in metric_targets(metric)
]
# The network has no branch that emits or curtails.
_UNMEASURED = {("branch", "emissions"), ("branch", "curtailment")}


@group_of("eur_validator", "map")
def test_the_listed_statistics_are_the_solved_record_rule(record: Path) -> None:
    assert sorted(_listed(record)) == sorted(PAIRS)
    assert {t for t, _ in PAIRS} == {"bus", "branch"}


@group_of("eur_validator", "map")
@pytest.mark.parametrize(
    ("target", "metric"), PAIRS, ids=[f"{t}-{m}" for t, m in PAIRS]
)
def test_every_listed_statistic_equals_the_engine(
    record: Path, target: MapTarget, metric: str
) -> None:
    _assert_equals_engine(record, metric, target)
    drawn = network_source_values(
        record, "AC", target, f"s:{metric}", step=None, start=None, end=None
    )
    assert any(drawn.values[0]) is ((target, metric) not in _UNMEASURED)


@one_worker
def test_the_bus_side_has_no_transmission_carriers_and_the_branch_side_is_drawn(
    solved_record_path: Path,
) -> None:
    path = solved_record_path

    bus = network_source_values(
        path, "AC", "bus", "s:energy_balance", step=None, start=None, end=None
    )
    branch = network_source_values(
        path, "AC", "branch", "s:transmission", step=None, start=None, end=None
    )
    with open_record(path) as reader:
        dropped = set(transmission_carriers(reader, "AC"))
        drawn = reader.transmission_branches("AC")

    assert {"DC"} <= dropped
    assert bus.carrier is not None
    assert not set(bus.carrier) & dropped
    assert branch.component is not None
    assert set(zip(branch.component, branch.members, strict=True)) == set(
        zip(drawn["component"], drawn["name"], strict=True)
    )
    assert {"Line", "Link"} <= set(branch.component)


@group_of("eur_validator", "map")
def test_a_static_statistic_is_one_row_and_no_steps(record: Path) -> None:
    body = network_source_values(
        record,
        "AC",
        "bus",
        "s:installed_capacity",
        step="M",
        start=None,
        end=None,
    )

    assert body.steps is None
    assert body.time_varying is False
    assert len(body.values) == 1
    assert body.unit == "MW"
    assert body.signed is False


@group_of("eur_validator", "map")
@pytest.mark.parametrize(
    ("target", "metric"), [("bus", "energy_balance"), ("branch", "transmission")]
)
@pytest.mark.parametrize(
    ("step", "windowed"),
    [("all", False), ("M", False), ("snapshot", False), ("D", True), ("W", True)],
)
def test_stepped_statistics_equal_the_engine(
    record: Path, target: MapTarget, metric: str, step: str, *, windowed: bool
) -> None:
    start = end = None
    if windowed:
        with open_record(record) as reader:
            stamps = sorted(pd.to_datetime(reader.snapshots()))
        start = stamps[len(stamps) // 4].to_pydatetime()
        end = stamps[min(len(stamps) - 1, len(stamps) // 4 + 24 * 10)].to_pydatetime()

    _assert_equals_engine(
        record,
        metric,
        target,
        step=None if step == "all" else step,
        start=start,
        end=end,
    )
    body = network_source_values(
        record,
        "AC",
        target,
        f"s:{metric}",
        step=step,
        start=start,
        end=end,
    )
    assert body.time_varying is True
    assert body.steps is not None
    assert len(body.steps.start) == len(body.steps.weight) == len(body.values)
    assert body.members


@group_of("eur_validator", "map")
@pytest.mark.parametrize(
    ("target", "metric"),
    [
        ("bus", "transmission"),
        ("bus", "prices"),
        ("branch", "prices"),
        ("bus", "overnight_cost"),
        ("bus", "system_cost"),
        ("branch", "system_cost"),
        ("bus", "nonesuch"),
    ],
)
def test_an_unlisted_statistic_is_not_found(
    record: Path, target: MapTarget, metric: str
) -> None:
    with pytest.raises(
        NotFoundError, match=f"statistic '{metric}' is not a map source"
    ):
        network_source_values(
            record, "AC", target, f"s:{metric}", step=None, start=None, end=None
        )


@one_worker
def test_an_unsolved_record_refuses_results_and_serves_installed_capacity() -> None:
    path = template(dispatch_network)[1]

    with pytest.raises(NotFoundError):
        network_source_values(
            path, None, "bus", "s:optimal_capacity", step=None, start=None, end=None
        )
    body = network_source_values(
        path, None, "bus", "s:installed_capacity", step=None, start=None, end=None
    )

    assert body.members
    assert any(v for v in body.values[0])


def test_a_record_with_no_bus_carrier_answers_nothing(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    path = tmp_path / "empty"
    write_network_record(n, path)

    body = network_source_values(
        path, None, "bus", "s:installed_capacity", step="M", start=None, end=None
    )

    assert body.members == []
    assert body.values == [[]]
    assert body.steps is None


# --- attributes -----------------------------------------------------------


@one_worker
def test_an_attribute_serves_the_same_shape(solved_record_path: Path) -> None:
    path = solved_record_path

    bus = network_source_values(
        path, None, "bus", "a:Bus.marginal_price", step="snapshot", start=None, end=None
    )
    line = network_source_values(
        path, None, "branch", "a:Line.s_nom", step=None, start=None, end=None
    )

    assert bus.component is None
    assert bus.carrier is None
    assert bus.steps is not None
    assert len(bus.values) == len(bus.steps.start) == 6
    assert line.steps is None
    assert line.component == ["Line"] * len(line.members)
    assert len(line.values) == 1
    assert line.unit == "MVA"
    assert line.signed is False


# --- source parsing -------------------------------------------------------


def test_parse_source_splits_on_the_first_dot() -> None:
    assert parse_source("s:installed_capacity") == ("statistic", "installed_capacity")
    assert parse_source("a:Bus.v_nom") == ("attribute", "Bus", "v_nom")
    assert parse_source("a:Link.a.b") == ("attribute", "Link", "a.b")


@pytest.mark.parametrize("text", ["x:foo", "foo", "a:Bus", "s:", "a:.x", "a:Bus."])
def test_parse_source_refuses_anything_else(text: str) -> None:
    with pytest.raises(UnprocessableError, match="source must be"):
        parse_source(text)


@pytest.fixture
def cell_budget(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Lower the stepped read cell budget."""

    def cap(limit: int) -> None:
        monkeypatch.setattr("recordstats.limits.MAX_STEP_CELLS", limit)

    return cap


class _NoStatistics:
    """A reader that fails the test once statistics run."""

    def __init__(self, reader: RecordReader) -> None:
        self._reader = reader

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reader, name)

    def statistics(self, query: object) -> object:
        msg = "statistics ran before the budget refusal"
        raise AssertionError(msg)


def _refused_before_statistics(path: Path, target: MapTarget = "bus") -> None:
    with open_record(path) as reader:
        resolved = resolve_carrier(reader, None)
        with pytest.raises(StatisticsQueryError, match="coarser step"):
            _statistic(
                cast("RecordReader", _NoStatistics(reader)),
                resolved,
                target,
                "energy_balance",
                step="snapshot",
                start=None,
                end=None,
            )


@one_worker
def test_repro_an_over_budget_map_read_is_refused_before_statistics_run(
    solved_record_path: Path, cell_budget: Callable[[int], None]
) -> None:
    path = solved_record_path
    cell_budget(1)

    _refused_before_statistics(path)


@one_worker
def test_a_bus_read_over_budget_through_its_carriers_is_refused_before_statistics(
    solved_record_path: Path, cell_budget: Callable[[int], None]
) -> None:
    path = solved_record_path
    full = network_source_values(
        path, None, "bus", "s:energy_balance", step="snapshot", start=None, end=None
    )
    assert full.steps is not None
    steps = len(full.steps.start)
    buses = len(set(full.members))
    assert len(full.members) > buses, "a bus needs several carriers for this check"
    cell_budget(len(full.members) * steps - 1)

    _refused_before_statistics(path)


@one_worker
def test_a_branch_read_budgets_every_branch_the_query_fetches(
    solved_record_path: Path, cell_budget: Callable[[int], None]
) -> None:
    path = solved_record_path
    with open_record(path) as reader:
        resolved = resolve_carrier(reader, None)
        assert resolved is not None
        steps = len(reader.steps("snapshot", None, None).start)
        drawn = reader.transmission_branches(resolved)[["component", "name"]]
        query = statistic_query(
            "energy_balance",
            "branch",
            resolved,
            is_datetime=reader.snapshot_is_timestamp,
        )
        fetched = reader.statistics(query).frame[["component", "name"]]
    assert len(fetched.drop_duplicates()) > len(drawn.drop_duplicates()), (
        "the query needs a branch the map does not draw for this check"
    )
    cell_budget(len(drawn.drop_duplicates()) * steps)

    _refused_before_statistics(path, "branch")
