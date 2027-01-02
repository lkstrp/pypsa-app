"""One reader of a stored record: a DuckDB cursor over a shared `RecordViews`.

A reader is cheap and private to one caller. Its cursor carries the TEMP objects the
engine builds per query, which DuckDB scopes per cursor, so two readers of one cached
record never see each other's scratch tables. The views themselves live on the shared
connection and are built once per record.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal, Self, cast

import pandas as pd

from recordstats import attributes, axis, buses, component_table, composition
from recordstats.attributes import AttributeValues
from recordstats.errors import (
    ComponentNotFoundError,
    FlatRecordRequired,
    RecordReadError,
)
from recordstats.limits import require_within_cell_budget
from recordstats.record import read_error
from recordstats.views import NAME_COLUMN, _quoted

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime
    from types import TracebackType

    from recordstats.attributes import ResolvedAttribute
    from recordstats.axis import Horizon, StepAxis
    from recordstats.component_table import ComponentPage, TableColumn
    from recordstats.composition import BusCarrierSummary, SnapshotSummary
    from recordstats.query import StatisticsFrame, StatisticsQuery
    from recordstats.tables import RecordTables
    from recordstats.time import Step
    from recordstats.views import RecordMeta, RecordViews, SourceSpec

# An output holding any of these frames means the record was solved.
_RESULT_OUTPUTS = frozenset({"p_nom_opt", "s_nom_opt", "e_nom_opt", "p", "p0"})

_CONNECTION_COLUMNS = ["name", "bus", "role", "order_key"]


class RecordReader:
    """A cursor on one record, handed out by `recordstats.cache.open_record`.

    `release` tells the cache the reader is done; it runs once, on `close`.
    """

    def __init__(self, views: RecordViews, release: Callable[[], None]) -> None:
        self.views = views
        self._release = release
        self._closed = False
        self._cursor = views.con.cursor()

    def component_columns(self, component: str) -> tuple[TableColumn, ...]:
        """Return the columns of `component`'s complete table, reading no row of it.

        Raises like `component_page`.
        """
        return component_table.component_columns(self, component)

    def component_page(  # noqa: PLR0913
        self,
        component: str,
        *,
        offset: int,
        limit: int,
        sort_by: str | None = None,
        sort_dir: Literal["asc", "desc"] = "asc",
        search: str | None = None,
        name_eq: str | None = None,
        text_chars: int | None = None,
    ) -> ComponentPage:
        """One page of `component`'s complete table.

        Each text comes back as its first `text_chars` characters, `None` for all.
        Filters and sorting see the whole text.

        Series cells match no `search` and sort last, other empty cells sort first.

        Raises `ComponentNotFoundError` for a type the record does not hold.
        """
        return component_table.component_page(
            self,
            component,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            name_eq=name_eq,
            text_chars=text_chars,
        )

    def rows(self, sql: str, params: dict[str, object]) -> list[tuple[Any, ...]]:
        """Run `sql` on this reader's cursor and return its rows as tuples."""
        try:
            return self._cursor.execute(sql, params).fetchall()
        except Exception as exc:
            raise read_error(exc, "the record could not be queried") from exc

    def query(self, sql: str, params: dict[str, object] | None = None) -> pd.DataFrame:
        """Run `sql` on this reader's cursor, the record's views included."""
        try:
            return self._cursor.execute(sql, params or {}).fetchdf()
        except Exception as exc:
            raise read_error(exc, "the record could not be queried") from exc

    def close(self) -> None:
        """Close the cursor and release the record, once."""
        if self._closed:
            return
        self._closed = True
        try:
            self._cursor.close()
        finally:
            self._release()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def components(self) -> frozenset[str]:
        return self.views.components

    @property
    def connected(self) -> frozenset[str]:
        return self.views.connected

    @property
    def outputs(self) -> frozenset[str]:
        return self.views.outputs

    @property
    def snapshot_is_timestamp(self) -> bool:
        return self.views.snapshot_is_timestamp

    @property
    def snapshot_count(self) -> int:
        return self.views.snapshot_count

    @property
    def meta(self) -> RecordMeta:
        return self.views.meta

    @property
    def snapshot_axis(self) -> str:
        return self.views.snapshot_axis

    @property
    def tables(self) -> RecordTables:
        return self.views.tables

    @property
    def snapshot_weightings(self) -> str:
        return self.views.snapshot_weightings

    @property
    def period_weightings(self) -> str:
        return self.views.period_weightings

    @property
    def scenario_weightings(self) -> str:
        return self.views.scenario_weightings

    @property
    def network_meta(self) -> str:
        return self.views.network_meta

    @property
    def network_metadata(self) -> str:
        return self.views.network_metadata

    def static_view(self, component: str) -> str:
        return self.views.static_view(component)

    def connections_view(self, component: str) -> str:
        return self.views.connections_view(component)

    def output_view(self, attribute: str) -> str:
        return self.views.output_view(attribute)

    def attribute_view(self, attribute: str) -> str:
        return self.views.attribute_view(attribute)

    def attribute_specs(self, component: str) -> dict[str, SourceSpec]:
        return self.views.attribute_specs(component)

    def component_description(self, component: str) -> str | None:
        return self.views.component_description(component)

    def static_columns(self, component: str) -> dict[str, str]:
        return self.views.static_columns(component)

    def view_columns(self, view: str) -> list[str]:
        return self.views.view_columns(view)

    def statistics(self, query: StatisticsQuery) -> StatisticsFrame:
        """`query` over this record: one single-network frame, no `network` column."""
        # Deferred so a reader that never runs statistics does not load the engine.
        from recordstats.engine import compute_on_reader  # noqa: PLC0415

        return compute_on_reader(query, self)

    def statistics_unit(self, query: StatisticsQuery) -> str | None:
        """Return the unit `statistics(query)` reports, without building its frame."""
        from recordstats.engine import metric_unit  # noqa: PLC0415

        return metric_unit(query, self)

    @property
    def flat(self) -> bool:
        """Whether the record is single-period and deterministic."""
        return not self.meta.multi_period and not self.meta.stochastic

    @property
    def has_results(self) -> bool:
        """Whether the record holds the outputs of a solve."""
        return bool(self.outputs & _RESULT_OUTPUTS)

    @property
    def has_prices(self) -> bool:
        """Whether the solve left bus prices.

        A mixed-integer solve returns no duals, which pypsa writes as prices of 0,
        so prices that are all 0 count only when the inputs make the solve linear.
        """
        if "marginal_price" in self.outputs:
            view = self.output_view("marginal_price")
            priced = self.query(f"SELECT 1 FROM {view} WHERE value <> 0 LIMIT 1")  # noqa: S608
            if not priced.empty:
                return True
        return self.has_results and not composition.has_integer_decisions(self)

    def require_flat(self) -> None:
        """Raise `FlatRecordRequired` unless the record is `flat`."""
        if not self.flat:
            raise FlatRecordRequired

    def static(
        self, component: str, columns: Sequence[str] | None = None
    ) -> pd.DataFrame:
        """`component`'s static frame, `name` first, then `columns` or all of them.

        Raises `ComponentNotFoundError` for a type the record does not hold,
        `RecordReadError` for a column the frame lacks.
        """
        view = self.views.static_view(component)
        available = self.views.static_columns(component)
        wanted = list(available) if columns is None else list(columns)
        unknown = [n for n in wanted if n != NAME_COLUMN and n not in available]
        if unknown:
            msg = f"'{component}' has no column {unknown[0]!r}"
            raise RecordReadError(msg)
        select = ", ".join(
            _quoted(name)
            for name in [NAME_COLUMN, *(c for c in wanted if c != NAME_COLUMN)]
        )
        return self.query(f"SELECT {select} FROM {view}")  # noqa: S608

    def text_bytes(self, component: str, column: str) -> int:
        """Return the bytes `column` of `component`'s static view holds as text.

        Raises like `static`.
        """
        view = self.views.static_view(component)
        if column not in self.views.static_columns(component):
            msg = f"'{component}' has no column {column!r}"
            raise RecordReadError(msg)
        total = f"coalesce(sum(strlen(CAST({_quoted(column)} AS VARCHAR))), 0)"
        frame = self.query(f"SELECT {total} AS n FROM {view}")  # noqa: S608
        return int(frame["n"].iloc[0])

    def static_minimums(
        self, component: str, columns: Sequence[str]
    ) -> dict[str, float | None]:
        """MIN of each numeric static column of `component`, all in one query.

        A column without values maps to `None`.
        """
        if not columns:
            return {}
        select = ", ".join(
            f"MIN({_quoted(name)}) AS m{i}" for i, name in enumerate(columns)
        )
        view = self.static_view(component)
        row = self.query(f"SELECT {select} FROM {view}").iloc[0]  # noqa: S608
        return {
            name: None if pd.isna(row[f"m{i}"]) else float(row[f"m{i}"])
            for i, name in enumerate(columns)
        }

    def bus_locations(self) -> pd.DataFrame:
        """One row per bus with its location and coordinates, `NaN` when unplaced."""
        return buses.bus_locations(self)

    def connections(self, component: str) -> pd.DataFrame:
        """`name, bus, role, order_key` of `component`'s connection rows.

        Empty when the record holds the type but nothing connects it; raises
        `ComponentNotFoundError` when it holds no such type.
        """
        if component not in self.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        if component not in self.connected:
            return pd.DataFrame(columns=_CONNECTION_COLUMNS)
        view = self.views.connections_view(component)
        return self.query(f"SELECT {', '.join(_CONNECTION_COLUMNS)} FROM {view}")  # noqa: S608

    def members(self, component: str) -> list[str]:
        """Every member name of `component`, sorted, inactive ones included."""
        return attributes.members(self, component)

    def carriers(self) -> list[str]:
        """Return the distinct non-null carriers of the buses, sorted."""
        if "Bus" not in self.components or "carrier" not in self.static_columns("Bus"):
            return []
        frame = self.query(
            f"SELECT DISTINCT carrier FROM {self.static_view('Bus')} "  # noqa: S608
            "WHERE carrier IS NOT NULL ORDER BY carrier"
        )
        return [str(carrier) for carrier in frame["carrier"]]

    def bus_carrier_summaries(
        self, *, loads: bool = True
    ) -> tuple[BusCarrierSummary, ...]:
        """One summary per bus carrier: unit, buses, asset carriers and load.

        Without `loads` every `load` is 0 and the Load series is not read.
        """
        return composition.bus_carrier_summaries(self, loads=loads)

    def asset_carriers(
        self, component: str, *, energy_only: bool = False
    ) -> tuple[str, ...]:
        """Return the sorted carriers of `component`.

        `energy_only` drops mass-bus assets.
        """
        return composition.asset_carriers(self, component, energy_only=energy_only)

    def snapshot_summary(self) -> SnapshotSummary:
        """Return the snapshot count, span, inferred step and weighted hours."""
        return composition.snapshot_summary(self)

    def component_counts(self) -> dict[str, int]:
        """Return the member count of each component the record holds."""
        return composition.component_counts(self)

    def countries(self) -> tuple[str, ...]:
        """Return the sorted bus countries, empty when Bus has no `country` column."""
        return composition.countries(self)

    def emission_factors(self) -> dict[str, float]:
        """Return the non-zero `Carrier.co2_emissions` values by carrier."""
        return composition.emission_factors(self)

    def co2_limit(self) -> float | None:
        """Return the tightest global CO2 cap below 1e12, None without one."""
        return composition.co2_limit(self)

    def metadata(self) -> dict[str, Any]:
        """Return the network's `meta`, each top-level value decoded from JSON."""
        frame = self.query(
            f"SELECT key, CAST(value AS VARCHAR) AS value FROM {self.network_metadata}"  # noqa: S608
        )
        return {
            str(key): json.loads(value)
            for key, value in zip(frame["key"], frame["value"], strict=True)
        }

    def snapshots(self) -> pd.Index:
        """Return the distinct snapshots ascending.

        It is a `DatetimeIndex` on a timestamp axis.
        """
        values = axis.axis(self)["snapshot"]
        if self.snapshot_is_timestamp:
            return pd.DatetimeIndex(values)
        return pd.Index(values)

    def horizon(self) -> Horizon | None:
        """Return the whole axis' start, end and count, `None` when it is empty."""
        return axis.horizon(axis.axis(self), is_datetime=self.snapshot_is_timestamp)

    def effective_step(self, step: Step | None) -> Step:
        """`step` or `"all"`; a non-timestamp axis coerces any other to `"snapshot"`."""
        return axis.effective_step(step, is_datetime=self.snapshot_is_timestamp)

    def steps(
        self,
        step: Step | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> StepAxis:
        """Return the buckets `step` cuts the (windowed) axis into.

        The effective step is applied.
        """
        return axis.bucket(self, step, start, end)[1]

    def weightings(self) -> pd.DataFrame:
        """`period, snapshot, objective, generators, stores`, one row per snapshot."""
        return self.query(
            "SELECT period, snapshot, objective, generators, stores "  # noqa: S608
            f"FROM {self.snapshot_weightings} ORDER BY period, snapshot"
        )

    def output_specs(self, component: str) -> dict[str, SourceSpec]:
        """Return the numeric registry Output attributes of `component`.

        Only those the record holds are returned.
        """
        return attributes.output_specs(self, component)

    def resolve_attribute(self, component: str, attribute: str) -> ResolvedAttribute:
        """Where `attribute` of `component` lives and how it reads.

        Raises `ComponentNotFoundError` and `AttributeNotFoundError`.
        """
        return attributes.resolve(self, component, attribute)

    def attribute_values(
        self,
        component: str,
        attribute: str,
        *,
        step: Step | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> AttributeValues:
        """`attribute` of every member of `component`, per step when it varies.

        Needs a flat record. A non-varying attribute reads one row and no
        steps; a varying one reads one row per bucket of `step` over the
        window.
        """
        self.require_flat()
        resolved = attributes.resolve(self, component, attribute)
        names = attributes.members(self, component)
        rows = attributes.member_rows(self, component, resolved, names)
        if not resolved.time_varying:
            raw = attributes.static_values(
                self, component, attribute, resolved, names, rows
            )
            return AttributeValues(resolved, names, None, [raw])
        buckets = axis.bucket(self, step, start, end)
        require_within_cell_budget(len(names), len(buckets[1].start))
        values = attributes.step_values(self, attribute, resolved, names, rows, buckets)
        return AttributeValues(resolved, names, buckets[1], values)

    def attribute_totals(self, component: str, attribute: str) -> list[float | None]:
        """One value per member over the whole horizon, sorted by member name.

        A non-varying attribute reads its static value. Needs a flat record.
        """
        self.require_flat()
        resolved = attributes.resolve(self, component, attribute)
        if resolved.dtype != "numeric":
            msg = f"attribute '{attribute}' is categorical and has no total"
            raise RecordReadError(msg)
        names = attributes.members(self, component)
        rows = attributes.member_rows(self, component, resolved, names)
        if resolved.time_varying:
            return attributes.horizon_totals(self, attribute, resolved, names, rows)
        return cast(
            "list[float | None]",
            attributes.static_values(self, component, attribute, resolved, names, rows),
        )

    def attribute_range(
        self, component: str, attribute: str
    ) -> tuple[float | None, float | None]:
        """MIN and MAX of `attribute` over `component`'s own members.

        Read from the static column, or from the long view of a varying attribute or an
        output, `(None, None)` when nothing holds a value.
        """
        resolved = attributes.resolve(self, component, attribute)
        if resolved.dtype != "numeric":
            return None, None
        if resolved.location == "static":
            column = _quoted(attribute)
            frame = self.query(
                f"SELECT MIN({column}) AS lo, MAX({column}) AS hi "  # noqa: S608
                f"FROM {self.static_view(component)}"
            )
        else:
            view = (
                self.output_view(attribute)
                if resolved.location == "output"
                else self.attribute_view(attribute)
            )
            frame = self.query(
                f"SELECT MIN(value) AS lo, MAX(value) AS hi FROM {view} "  # noqa: S608
                f"WHERE name IN (SELECT name FROM {self.static_view(component)})"
            )
        low, high = frame.iloc[0]["lo"], frame.iloc[0]["hi"]
        return (
            None if pd.isna(low) else float(low),
            None if pd.isna(high) else float(high),
        )

    def port_attribute(self, component: str, attribute: str) -> pd.DataFrame:
        """`name, bus, value` of the snapshot-less rows of a connection attribute.

        Only `component`'s own members, and needs a flat record.
        """
        self.require_flat()
        members = self.static_view(component)
        return self.query(
            f"SELECT name, bus, value FROM {self.attribute_view(attribute)} "  # noqa: S608
            f"WHERE snapshot IS NULL AND name IN (SELECT name FROM {members})"
        )

    def varying_members(self, component: str, attribute: str) -> frozenset[str]:
        """Return the `component` names with a per-snapshot row for `attribute`.

        The long attribute view has no component column, so a name shared across
        components also matches when another component varies it.
        """
        members = self.static_view(component)
        found = self.query(
            f"SELECT DISTINCT name FROM {self.attribute_view(attribute)} "  # noqa: S608
            f"WHERE snapshot IS NOT NULL AND name IN (SELECT name FROM {members})"
        )
        return frozenset(found["name"].astype(str))

    def positive_members(self, component: str, attribute: str) -> frozenset[str]:
        """Return the `component` names with a positive value of an input `attribute`.

        A value counts with or without a snapshot. A name shared across components
        also matches on another component's value, as in `varying_members`.
        """
        members = self.static_view(component)
        found = self.query(
            f"SELECT DISTINCT name FROM {self.attribute_view(attribute)} "  # noqa: S608
            f"WHERE value > 0 AND name IN (SELECT name FROM {members})"
        )
        return frozenset(found["name"].astype(str))

    def transmission_branches(self, bus_carrier: str | None) -> pd.DataFrame:
        """Branches with at least two ports on one bus carrier, exact strings.

        Columns `component`, `name`, `carrier`, `bus_carrier`; `None` considers
        every bus carrier.
        """
        # Deferred like `statistics`, so the engine's SQL builders load on first use.
        from recordstats.assets import transmission_branches  # noqa: PLC0415

        return transmission_branches(self, bus_carrier)
