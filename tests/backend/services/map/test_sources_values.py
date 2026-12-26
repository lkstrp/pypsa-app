"""The map values service: parity, sparse inputs and validation."""

# `result.values` is the response's `values` field, not a DataFrame's.
# ruff: noqa: PD011

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.map.values import (
    network_source_values,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    AttributeNotFoundError,
    ComponentNotFoundError,
    RecordReader,
)
from tests.backend.services.map.helpers import _catalog_network
from tests.support.networks import (
    drop_record_rows,
    solved,
)
from tests.support.record_copies import template

if TYPE_CHECKING:
    from pathlib import Path


# --- values service section ---------------------------------------------
#
# `network_source_values` is exercised for parity against the in-memory
# network a record is written from: the component's own static frame for a
# static source, `n.<component>_t.<attr>` resampled with pandas for a
# time-varying one.


# --- static parity: reuses `record_path` (`_catalog_network`, unsolved) ----


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("map_records")


def test_static_line_s_nom_equals_the_component_frame(record_path: Path) -> None:
    n = _catalog_network()
    result = network_source_values(
        record_path, None, "branch", "a:Line.s_nom", step=None, start=None, end=None
    )

    assert result.time_varying is False
    assert result.steps is None
    assert result.members == sorted(n.lines.index)
    assert result.values == [
        [pytest.approx(v) for v in n.lines.loc[result.members, "s_nom"]]
    ]


def test_a_categorical_attribute_has_no_values_to_draw(record_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="categorical"):
        network_source_values(
            record_path, None, "bus", "a:Bus.country", step=None, start=None, end=None
        )


# --- connection scoping: a three-port and a two-port Link -------------


def _connection_network() -> pypsa.Network:
    """A three-port and a two-port Link, sharing the `efficiency` attribute.

    `conv3`'s `efficiency`/`efficiency2` fold into one manifest attribute
    keyed per output bus (datarecord's own `bus="connection"` scoping), and
    the canonical (first output, lowest connection `order_key`) port must
    read back the same value `n.links.efficiency` reports - the
    `bus1`-relative one, never `efficiency2`'s `bus2` value.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2"])
    n.add("Bus", ["a0", "a1"], carrier="AC")
    n.add("Bus", "h0", carrier="H2")
    n.add(
        "Link",
        "conv3",
        bus0="a0",
        bus1="a1",
        bus2="h0",
        p_nom=5.0,
        efficiency=0.5,
        efficiency2=0.3,
    )
    n.add("Link", "plain", bus0="a0", bus1="a1", p_nom=5.0, efficiency=0.9)
    return n


@pytest.fixture
def connection_record_path() -> Path:
    return template(_connection_network)[1]


def test_link_efficiency_matches_the_component_frame(
    connection_record_path: Path,
) -> None:
    n = _connection_network()
    result = network_source_values(
        connection_record_path,
        None,
        "branch",
        "a:Link.efficiency",
        step=None,
        start=None,
        end=None,
    )

    assert result.time_varying is True
    expected = n.links["efficiency"].to_dict()
    for row in result.values:
        actual = dict(zip(result.members, row, strict=True))
        assert actual == pytest.approx(expected)


# --- output/aggregation parity and sparse `p_max_pu` fixtures -----------


def _values_dispatch_network(*, snapshots: pd.DatetimeIndex) -> pypsa.Network:
    """One Line and three parallel Links sharing `p_max_pu` in three shapes.

    `lk_series` carries a genuine per-snapshot override, `lk_scalar` a
    scalar (broadcast) override, `lk_default` none at all - the sparse
    fixtures the values service must coalesce (`per-snapshot row, broadcast
    row, default`) correctly. `lk_default` alone can always cover `load1`
    (`p_nom=20` against a peak demand of 5), so the other two may sit idle.
    """
    n = pypsa.Network()
    n.set_snapshots(snapshots)
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0, x=0.1, r=0.01)
    n.add(
        "Link",
        "lk_series",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=pd.Series([1.0, 0.4, 0.7, 0.6, 0.9, 0.3], index=n.snapshots),
    )
    n.add(
        "Link",
        "lk_scalar",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=0.3,
        efficiency=0.8,
    )
    n.add("Link", "lk_default", bus0="b0", bus1="b1", p_nom=20.0)
    n.add("Generator", "g0", bus="b0", p_nom=100.0, marginal_cost=1.0, carrier="gas")
    n.add(
        "Load",
        "load1",
        bus="b1",
        p_set=pd.Series([1.0, 3.0, 5.0, 2.0, 4.0, 1.5], index=n.snapshots),
    )
    return n


def _solved_values_network() -> pypsa.Network:
    """Six hourly snapshots from 22:00, so a `D` step carries weights [2, 4]."""
    n = _values_dispatch_network(
        snapshots=pd.date_range("2024-01-01 22:00", periods=6, freq="h")
    )
    return solved(n)


@pytest.fixture
def dispatch_values_network() -> pypsa.Network:
    return template(_solved_values_network)[0]


@pytest.fixture
def dispatch_values_record_path() -> Path:
    return template(_solved_values_network)[1]


def test_link_p0_daily_means_match_the_resampled_reference(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p0",
        step="D",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.links_t.p0.resample("D").mean()

    assert result.steps.start == [ts.isoformat() for ts in reference.index]
    assert result.members == sorted(dispatch_values_network.links.index)
    for step_idx in range(len(reference.index)):
        for member_idx, name in enumerate(result.members):
            expected = float(reference.iloc[step_idx][name])
            assert result.values[step_idx][member_idx] == pytest.approx(
                expected, abs=1e-6
            )


def test_bus_marginal_price_daily_means_match_the_resampled_reference(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "bus",
        "a:Bus.marginal_price",
        step="D",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.buses_t.marginal_price.resample("D").mean()

    assert result.members == sorted(dispatch_values_network.buses.index)
    for step_idx in range(len(reference.index)):
        for member_idx, name in enumerate(result.members):
            expected = float(reference.iloc[step_idx][name])
            assert result.values[step_idx][member_idx] == pytest.approx(
                expected, abs=1e-6
            )


def test_step_all_returns_the_whole_horizon_mean_for_a_mean_source(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p_max_pu",
        step="all",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.get_switchable_as_dense(
        "Link", "p_max_pu"
    ).mean()

    assert result.steps is not None
    assert result.steps.start == [dispatch_values_network.snapshots[0].isoformat()]
    assert result.steps.weight == [6.0]
    for member_idx, name in enumerate(result.members):
        assert result.values[0][member_idx] == pytest.approx(
            float(reference[name]), abs=1e-6
        )


def test_a_windowed_request_matches_the_windows_resample(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    snapshots = list(dispatch_values_network.snapshots)
    start, end = snapshots[1], snapshots[4]

    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p0",
        step="snapshot",
        start=start,
        end=end,
    )
    reference = dispatch_values_network.links_t.p0.loc[snapshots[1:4]]

    assert result.steps.start == [ts.isoformat() for ts in snapshots[1:4]]
    for step_idx, ts in enumerate(snapshots[1:4]):
        for member_idx, name in enumerate(result.members):
            assert result.values[step_idx][member_idx] == pytest.approx(
                float(reference.loc[ts, name]), abs=1e-6
            )


@pytest.mark.parametrize(
    ("member", "expected"),
    [
        pytest.param("lk_default", [1.0] * 6, id="no-override-reads-manifest-default"),
        pytest.param("lk_scalar", [0.3] * 6, id="scalar-broadcast-reads-own-value"),
        pytest.param(
            "lk_series", [1.0, 0.4, 0.7, 0.6, 0.9, 0.3], id="series-matches-own-series"
        ),
    ],
)
def test_a_p_max_pu_member_reads_its_own_value_at_every_step(
    dispatch_values_record_path: Path, member: str, expected: list[float]
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result.members.index(member)

    assert [row[index] for row in result.values] == pytest.approx(expected)


# --- a member missing its output row entirely --------------------------


def _output_sparse_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add(
        "Link",
        "lk_ext",
        bus0="b0",
        bus1="b1",
        p_nom=5.0,
        p_nom_extendable=True,
        p_nom_max=5.0,
        capital_cost=1.0,
    )
    n.add("Link", "lk_plain", bus0="b0", bus1="b1", p_nom=100.0)
    n.add("Generator", "g0", bus="b0", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("Load", "load0", bus="b1", p_set=20.0)
    return n


def _drop_output_rows(record_path: Path, attribute: str, name: str) -> None:
    """Delete every `name` row from `record_path`'s `outputs/<attribute>.parquet`.

    A test-only surgical rewrite (in the style of
    the other record-surgery helpers): pypsa's own dense
    result frames always carry a row for every member (even inactive or
    non-extendable ones), so a genuinely row-less member can only be
    produced by editing the record directly.
    """
    drop_record_rows(
        record_path / "attributes" / f"{attribute}.parquet", "entity = ?", [name]
    )


@pytest.fixture
def output_sparse_record_path(tmp_path: Path) -> Path:
    n = _output_sparse_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    path = tmp_path / "output-sparse-record"
    write_network_record(n, path)
    _drop_output_rows(path, "mu_upper", "lk_plain")
    return path


@pytest.fixture
def all_nan_dual_record_path(tmp_path: Path) -> Path:
    """`lk_plain`'s `mu_upper` present at every snapshot, but NULL-valued.

    Unlike `output_sparse_record_path`, no surgery is needed: pypsa itself
    writes an all-NaN `_t` column for a dual it never assigned, and the
    record stores that as a NULL `value` in an otherwise ordinary,
    per-snapshot row - the row is present, just NULL, which is a different
    shape than a genuinely absent row and must coalesce the same way.
    """
    n = _output_sparse_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    n.links_t.mu_upper["lk_plain"] = float("nan")
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    path = tmp_path / "all-nan-dual-record"
    write_network_record(n, path)
    return path


@pytest.mark.parametrize(
    "fixture_name", ["output_sparse_record_path", "all_nan_dual_record_path"]
)
def test_a_member_without_a_dual_reads_the_registry_default_not_zero(
    fixture_name: str, request: pytest.FixtureRequest
) -> None:
    """`Link.mu_upper`'s registry default is NaN, never 0.

    `lk_plain` has either no row at all (surgically stripped) or a NULL-valued
    per-snapshot row. Both must fall through the coalesce to `None`
    (`clean_float(nan)`), not read as 0: `SUM` skips a NULL `value` while
    `COUNT(*)` still counts the row as covered, so NULLs must be excluded
    from the covered set.
    """
    result = network_source_values(
        request.getfixturevalue(fixture_name),
        None,
        "branch",
        "a:Link.mu_upper",
        step=None,
        start=None,
        end=None,
    )
    index = result.members.index("lk_plain")

    assert all(row[index] is None for row in result.values)
    # The fixture exercises the fallback: `lk_ext` kept its real, non-null rows.
    kept_index = result.members.index("lk_ext")
    assert all(row[kept_index] is not None for row in result.values)


# --- validation: component and source resolution, injection safety ------


def _values(record_path: Path, target: str, source: str) -> Any:
    return network_source_values(
        record_path,
        None,
        target,
        source,
        step=None,
        start=None,
        end=None,
    )


@pytest.mark.parametrize(
    ("target", "source", "error"),
    [
        pytest.param(
            "branch", "a:Transformer.s_nom", ComponentNotFoundError, id="absent-type"
        ),
        pytest.param(
            "branch",
            "a:Generator.p_nom",
            ComponentNotFoundError,
            id="outside-map-components",
        ),
        pytest.param(
            "bus",
            "a:Line.s_nom",
            ComponentNotFoundError,
            id="component-of-other-target",
        ),
        pytest.param(
            "branch",
            "a:Bus.v_nom",
            ComponentNotFoundError,
            id="bus-attribute-on-branch",
        ),
        pytest.param(
            "bus", "a:Bus.nonesuch", AttributeNotFoundError, id="unknown-attribute"
        ),
        pytest.param(
            "bus",
            "a:Bus.installed_capacity",
            AttributeNotFoundError,
            id="statistics-name-is-no-attribute",
        ),
        pytest.param("bus", "s:nonesuch", NotFoundError, id="unknown-statistic"),
        pytest.param("bus", "x:foo", UnprocessableError, id="neither-form"),
        pytest.param(
            "bus", "a:Bus.p", AttributeNotFoundError, id="output-on-unsolved-record"
        ),
    ],
)
def test_an_unresolvable_source_is_rejected(
    record_path: Path, target: str, source: str, error: type[Exception]
) -> None:
    with pytest.raises(error):
        _values(record_path, target, source)


def test_an_injection_shaped_source_name_never_reaches_sql(
    record_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hostile source name is rejected by `resolve_source` before any SQL is built."""
    executed: list[str] = []
    original_query = RecordReader.query

    def _spy(
        self: RecordReader, sql: str, params: dict[str, object] | None = None
    ) -> pd.DataFrame:
        executed.append(sql)
        return original_query(self, sql, params)

    monkeypatch.setattr(RecordReader, "query", _spy)
    payload = "p; DROP TABLE x"

    with pytest.raises(AttributeNotFoundError):
        _values(record_path, "bus", f"a:Bus.{payload}")

    # `resolve_source` checks names without `RecordReader.query`, so the spy sees no
    # traffic and the payload must never appear in it.
    assert not any(payload in sql for sql in executed)
