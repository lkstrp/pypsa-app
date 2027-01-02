"""The per-record view registry, one `RecordViews` per opened record.

The record's layout is rebuilt into the stable named SQL views the reader and the
engine read: `static_<C>`, `conn_<C>`, `input_<a>`, `output_<a>`, `dim_snapshot`,
`snapshot_weightings`, `period_weightings`, `scenario_weightings`, `network_meta`
(typed as `RecordMeta`) and `network_metadata` (the network's `n.meta`, one row per
top-level key).

Nothing is computed at construction. The record's schema facts and every view are
built on first use, under a lock, so one instance serves many readers.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from functools import cache, cached_property
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypedDict, cast

import pypsa
from pypsa.components.types import all_components
from pypsa.descriptors import _update_ports_component_attrs

from recordstats.errors import (
    ComponentNotFoundError,
    CorruptRecordError,
    RecordReadError,
)
from recordstats.limits import MAX_TABLE_BYTES
from recordstats.record import (
    close_datarecord,
    corrupt,
    port_columns,
    read_error,
    record_name,
)
from recordstats.tables import RecordTables

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pandas as pd
    from datarecord import AttributeSpec, PropertySpec, Record
    from duckdb import DuckDBPyRelation


class SourceSpec(TypedDict):
    """One manifest-declared input attribute, in this module's own vocabulary.

    `datarecord.AttributeSpec` never leaves the kernel. `dtype` is the DuckDB type the
    record door serves, `"DOUBLE"` for a varying attribute since `attribute_view()`
    always casts `value` to DOUBLE. `time_varying` is whether the manifest declares
    dims for it, `connection` whether it is scoped to a component's connection (a
    port) rather than the component itself, e.g. a `Link`'s `efficiency`. Non-finite
    defaults (`inf` capacity bounds) pass through as-is. `description` is the
    attribute's own description, `None` when the record carries none.
    """

    dtype: str
    default: Any
    unit: str | None
    description: str | None
    time_varying: bool
    connection: bool


# Columns of every long input/output view, one row per attribute value that
# differs from its default.
LONG_COLUMNS = (
    "name",
    "bus",
    "snapshot",
    "period",
    "scenario",
    "attribute",
    "breakpoint",
    "value",
)

# The member name is the table's index rather than a column of it.
NAME_COLUMN = "name"

# How a view files a row, not attributes of the component.
BOOKKEEPING_COLUMNS = frozenset({"scenario", "order_key"})

# Prefix keeping internal view names clear of the public ones.
_INTERNAL_PREFIX = "_rec_"


@dataclass(frozen=True)
class PeriodWeighting:
    """One investment period's objective weighting and length in years."""

    period: int
    objective: float
    years: float


@dataclass(frozen=True)
class ScenarioWeight:
    """One stochastic scenario and its probability weight."""

    scenario: str
    weight: float


@dataclass(frozen=True)
class RecordMeta:
    """The network-level facts a record carries beside its components."""

    objective: float | None
    objective_constant: float | None
    periods: tuple[PeriodWeighting, ...]
    scenarios: tuple[ScenarioWeight, ...]
    multi_period: bool

    @property
    def solved(self) -> bool:
        """Whether the network carries an objective value."""
        return self.objective is not None

    @property
    def stochastic(self) -> bool:
        """Whether the network has scenarios."""
        return bool(self.scenarios)


def _optional_float(value: object, fact: str) -> float | None:
    try:
        return None if value is None else float(cast("Any", value))
    except (TypeError, ValueError) as exc:
        msg = f"the stored record is malformed: {fact} is not a number"
        raise CorruptRecordError(msg) from exc


class _Column(NamedTuple):
    """One pypsa column of a component type, and where the record keeps it."""

    pypsa: str
    record: str
    # None for a column that is no per-port attribute.
    port: int | None
    output: bool


class TableField(NamedTuple):
    """One column of a component's complete table, and where the record keeps it."""

    name: str
    dtype: str
    group: Literal["input", "result", "own"]
    unit: str | None
    description: str | None
    default: bool | int | float | str | None
    source: Literal["property", "bus", "attribute"]
    record: str
    port: int | None


# The record dimension that owns each type outside the `entity` dimension.
_OWN_DIMENSION = {
    "Bus": "bus",
    "Carrier": "carrier",
    "GlobalConstraint": "global_constraint",
    "LineType": "line_type",
    "SubNetwork": "sub_network",
    "TransformerType": "transformer_type",
}

# Dimensions an attribute may vary over besides the one that owns it.
_AXES = frozenset({"scenario", "snapshot"})


@cache
def _ported_network(labels: tuple[str, ...]) -> pypsa.Network:
    """Build an empty network whose Link/Process carry a port for every one of `labels`.

    `labels` are port numbers, `'2'` for `bus2`. Mirrors pypsa's reader expansion
    (`bus2`, `p2`, ...). Cached, never mutate it.
    """
    n = pypsa.Network()
    wanted = [f"bus{label}" for label in labels if int(label) > 1]
    if wanted:
        _update_ports_component_attrs(n, where=wanted, c_name=["Link", "Process"])
    return n


def _type_columns(
    n: pypsa.Network, ctype: str, custom: dict[str, str]
) -> list[_Column]:
    """Every pypsa column of `ctype` (inputs and outputs) with its record address."""
    c = n.components[ctype]
    ports = port_columns(c)
    columns = []
    for pcol in c.defaults.index:
        if pcol in ("name", "carrier"):
            continue
        record, port = ports.get(pcol) or record_name(ctype, pcol)
        output = str(c.defaults.loc[pcol, "status"]).startswith("Output")
        columns.append(_Column(pcol, record, port, output))
    registry = set(c.defaults.index)
    columns.extend(
        _Column(pcol, record, None, output=False)
        for record, pcol in custom.items()
        if pcol not in registry
    )
    return columns


def _attribute_owner(spec: AttributeSpec) -> str | None:
    """Return the one dimension `spec` is declared over beyond scenario and snapshot."""
    owners = set(spec.dims) - _AXES
    return next(iter(owners)) if len(owners) == 1 else None


def _is_registry_type(ctype: str) -> bool:
    """Whether pypsa's component registry knows `ctype`."""
    return ctype in {ct.name for ct in all_components.values()}


_DUCKDB_TYPES = {
    "bool": "BOOLEAN",
    "datetime": "TIMESTAMP",
    "float": "DOUBLE",
    "int": "BIGINT",
}


def _duckdb_type(dtype: object) -> str:
    """Return a schema dtype name as DuckDB's.

    The names are `float`, `int`, `bool`, `datetime` and `str`.
    """
    return _DUCKDB_TYPES.get(str(dtype), "VARCHAR")


def _literal(value: object) -> str:
    """Return a manifest default (or a type/port label) as a SQL literal."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isinf(value):
            sign = "-" if value < 0 else ""
            return f"CAST('{sign}Infinity' AS DOUBLE)"
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _nullable(value: float | None) -> str:
    """Return a float as a SQL literal, `NULL` for none."""
    return "NULL" if value is None else _literal(value)


# The weighting columns a snapshot carries, in view order.
_WEIGHTINGS = ("objective", "generators", "stores")


def _registry_text(value: object) -> str | None:
    """Return a registry cell as text, `None` for an empty one."""
    return value if isinstance(value, str) and value not in ("", "n/a") else None


def _registry_value(value: Any, dtype: str) -> bool | int | float | str | None:
    """Return a registry default as a value of the DuckDB type `dtype`."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if dtype == "VARCHAR":
        return value if isinstance(value, str) else None
    if dtype == "BOOLEAN":
        return bool(value)
    if dtype == "BIGINT" and math.isfinite(value):
        return int(value)
    return float(value) if dtype == "DOUBLE" else None


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


class RecordViews:
    """The named DuckDB views over one record, shared by every reader of it.

    Every view lives on the record's own connection and is created at most once, on
    first ask, under `lock`. The schema facts (`components`, `connected`, `outputs`,
    ...) are read on first use too.
    """

    def __init__(self, record: Record, table_bytes: int = MAX_TABLE_BYTES) -> None:
        self._record = record
        self.con = record.con
        self.lock = threading.RLock()
        self._internal: set[str] = set()
        self._views: set[str] = set()
        self._table_fields: dict[str, list[TableField]] = {}
        # Length of the text in each component table, measured once.
        self.text_bytes: dict[str, int] = {}
        self.tables = RecordTables(self, table_bytes)
        # By branch type, filled by `operation`: whether only its `p0` is stored.
        self.p_unstored: dict[str, bool] = {}

    @cached_property
    def components(self) -> frozenset[str]:
        """The component types the record holds, own-dimension types included."""
        with self.lock, corrupt("its entities"):
            rows = self._record.properties["entity"].project("ctype").distinct()
            found = {str(row[0]) for row in rows.fetchall()}
            for ctype, dim in _OWN_DIMENSION.items():
                if self._record.properties[dim].limit(1).fetchall():
                    found.add(ctype)
            return frozenset(found)

    @cached_property
    def _network(self) -> pypsa.Network:
        with self.lock:
            return _ported_network(self._port_labels())

    @cached_property
    def _known(self) -> list[str]:
        return [ctype for ctype in self.components if _is_registry_type(ctype)]

    @cached_property
    def _custom(self) -> dict[str, dict[str, str]]:
        custom = self._record.schema.meta.get("custom_columns") or {}
        # A custom column keeps its own name in the record.
        return {
            ctype: {c: c for c in (*(custom.get(ctype) or ()), *self._unlisted(ctype))}
            for ctype in self._known
        }

    def _unlisted(self, ctype: str) -> list[str]:
        """Return the own attributes of `ctype` that `custom_columns` does not list."""
        # `custom_columns` lists entity types only.
        dim = _OWN_DIMENSION.get(ctype)
        if dim is None:
            return []
        columns = self._defaults[ctype].index
        registry = set(columns) | {record_name(ctype, c)[0] for c in columns}
        return [
            name
            for name, spec in self._record.schema.attributes.items()
            if _attribute_owner(spec) == dim and name not in registry
        ]

    @cached_property
    def _defaults(self) -> dict[str, pd.DataFrame]:
        network = self._network
        return {ctype: network.components[ctype].defaults for ctype in self._known}

    @cached_property
    def _columns(self) -> dict[str, list[_Column]]:
        network = self._network
        return {
            ctype: _type_columns(network, ctype, self._custom[ctype])
            for ctype in self._known
        }

    @cached_property
    def connected(self) -> frozenset[str]:
        """The component types the record holds connection rows for."""
        with self.lock:
            return self._connected_types()

    @cached_property
    def outputs(self) -> frozenset[str]:
        """The pypsa output attributes the record holds.

        A type's attribute counts when the type holds rows of it and, for a per-port
        attribute, has that port in the connection table. Read off datarecord's owner
        map rather than probing each type, attribute and port.
        """
        with self.lock:
            ports = self._ports_by_type()
            own: set[str] | None = None
            found: set[str] = set()
            for ctype, columns in self._columns.items():
                if ctype in _OWN_DIMENSION:
                    # `flags(ctype=...)` refuses labels outside the entity dimension,
                    # and `_holds` keeps these to the type's own dimension.
                    if own is None:
                        with corrupt("its attributes"):
                            own = set(self._record.flags())
                    held = own
                else:
                    with corrupt(f"the {ctype} attributes"):
                        held = set(self._record.flags(ctype=ctype))
                found.update(
                    col.pypsa
                    for col in columns
                    if col.output
                    and col.record in held
                    and self._holds(ctype, col.record)
                    and (col.port is None or col.port in ports.get(ctype, ()))
                )
            return frozenset(found)

    def _ports_by_type(self) -> dict[str, set[int]]:
        """Map each entity type to the connection ports it has."""
        with corrupt("its connections"):
            rows = self.con.execute(
                "SELECT DISTINCT e.ctype, c.connection.port "  # noqa: S608
                f"FROM {self._connections()} c "
                f"JOIN {self._entities()} e ON e.entity = c.connection.entity"
            ).fetchall()
        ports: dict[str, set[int]] = {}
        for ctype, port in rows:
            if port is not None:
                ports.setdefault(str(ctype), set()).add(int(port))
        return ports

    @cached_property
    def snapshot_count(self) -> int:
        """How many snapshots the record's axis holds."""
        with self.lock:
            return self._snapshot_count()

    @cached_property
    def snapshot_is_timestamp(self) -> bool:
        """Whether the snapshot's `timestep` holds timestamps, not an Int64 index."""
        schema = self._record.schema
        axis = schema.over("snapshot")["timestep"]
        return str(schema.dimensions[axis].dtype) == "datetime"

    @cached_property
    def multi_period(self) -> bool:
        """Whether the snapshot struct carries a `period` field."""
        return "period" in self._record.schema.over("snapshot")

    @cached_property
    def _stochastic(self) -> bool:
        with corrupt("its scenarios"):
            return bool(self._record.dimensions["scenario"].limit(1).fetchall())

    def static_view(self, component: str) -> str:
        """Return the `static_<component>` view name.

        The view is the component's whole static frame.

        Raises `ComponentNotFoundError` when the record holds no such component.
        """
        view = f"static_{component}"
        if component not in self.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        with self.lock:
            if view not in self._views:
                self._create(view, self._static_sql(component))
        return view

    def attribute_specs(self, component: str) -> dict[str, SourceSpec]:
        """Return the record's input-attribute specs for `component`.

        The result is `{}` if it holds none.
        """
        if component not in self.components or component not in self._columns:
            return {}
        specs: dict[str, SourceSpec] = {}
        for col in self._columns[component]:
            if col.output or not self._holds(component, col.record):
                continue
            spec = self._record.schema.attributes[col.record]
            connection = "connection" in spec.dims
            varying = "snapshot" in spec.dims
            if connection and not varying:
                continue
            specs[col.pypsa] = {
                "dtype": "DOUBLE" if varying else _duckdb_type(spec.dtype),
                "default": self._default(spec, component),
                "unit": spec.unit,
                "description": spec.description
                or self._registry_description(component, col.pypsa),
                "time_varying": varying,
                "connection": connection,
            }
        owner = self._owner(component)
        if owner != "entity":
            # An own dimension's custom columns are properties the registry lacks.
            for column, prop in self._record.schema.properties[owner].items():
                if column not in self._defaults[component].index:
                    specs.setdefault(
                        column,
                        {
                            "dtype": _duckdb_type(prop.dtype),
                            "default": None,
                            "unit": prop.unit,
                            "description": prop.description or None,
                            "time_varying": False,
                            "connection": False,
                        },
                    )
        return specs

    def component_description(self, component: str) -> str | None:
        """PyPSA's description of the `component` type, `None` when absent."""
        if not _is_registry_type(component):
            return None
        return pypsa.components.types.get(component).description or None

    def _registry_description(self, component: str, column: str) -> str | None:
        """PyPSA's description of `component`'s `column`, `None` when absent."""
        defaults = self._defaults[component]
        if column not in defaults.index or "description" not in defaults.columns:
            return None
        text = defaults.loc[column, "description"]
        return text if isinstance(text, str) and text else None

    def static_columns(self, component: str) -> dict[str, str]:
        """`component`'s static frame, column name to DuckDB type.

        Bookkeeping columns (`name`, `scenario`, `order_key`) are excluded. Raises
        `ComponentNotFoundError` like `static_view()`.
        """
        columns = self._view_types(self.static_view(component))
        return {
            name: dtype
            for name, dtype in columns.items()
            if name != NAME_COLUMN and name not in BOOKKEEPING_COLUMNS
        }

    def view_columns(self, view: str) -> list[str]:
        """Return the column names of `view`, read from the catalog."""
        return list(self._view_types(view))

    def _view_types(self, view: str) -> dict[str, str]:
        with self.lock:
            relation = self.con.table(view)
            return {
                name: str(dtype)
                for name, dtype in zip(relation.columns, relation.types, strict=True)
            }

    def connections_view(self, component: str) -> str:
        """Return the `conn_<component>` view name, the component's connection rows.

        Raises `ComponentNotFoundError` when the record holds no connection
        rows for such a component.
        """
        view = f"conn_{component}"
        if component not in self.connected:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        with self.lock:
            if view not in self._views:
                # A branch has a `bus0`, a one-port type attaches at its one bus.
                branch = "bus0" in self._defaults[component].index
                role = (
                    "CASE c.connection.port WHEN 0 THEN 'input' ELSE 'output' END"
                    if branch
                    else "'attached'"
                )
                sql = (
                    "SELECT c.connection.entity AS name, c.bus AS bus, "  # noqa: S608
                    f"{role} AS role, "
                    "CAST(c.connection.port AS INTEGER) AS order_key "
                    f"FROM {self._connections()} c "
                    f"JOIN {self._entities()} e ON e.entity = c.connection.entity "
                    f"WHERE e.ctype = {_literal(component)}"
                )
                self._create(view, sql)
        return view

    def output_view(self, attribute: str) -> str:
        """Return the `output_<attribute>` view name.

        Its columns are `LONG_COLUMNS` with `value` as DOUBLE. Zero rows when the record
        holds no such output attribute, rather than an error, since an absent output
        means every value is 0.
        """
        return self._long_view("output", attribute)

    def attribute_view(self, attribute: str) -> str:
        """Return the `input_<attribute>` view name.

        Its columns are `LONG_COLUMNS` with `value` as DOUBLE. Zero rows when the record
        holds no such input attribute.
        """
        return self._long_view("input", attribute)

    def series_view(self, record_attribute: str) -> str:
        """Return the name of the view over `record_attribute`'s own frame.

        Columns `name`, `port` (NULL for an attribute without one), `scenario`,
        `snapshot`, `period` and `value`, one row per stored value, with no join to
        the network. Zero rows when the record holds no such attribute.
        """
        if not record_attribute.isidentifier():
            msg = f"Attribute '{record_attribute}' is not a valid view name"
            raise RecordReadError(msg)
        view = f"{_INTERNAL_PREFIX}series_{record_attribute}"
        with self.lock:
            if view not in self._views:
                self._create(view, self._series_sql(record_attribute))
        return view

    def series_address(
        self, component: str, attribute: str
    ) -> tuple[str, int | None] | None:
        """Return the record attribute and port of `component`'s output `attribute`.

        `None` when the record declares no such output for the type.
        """
        if component not in self.components:
            return None
        for col in self._columns.get(component, ()):
            if (
                col.output
                and col.pypsa == attribute
                and self._holds(component, col.record)
            ):
                return col.record, col.port
        return None

    def series_ports(self, record_attribute: str) -> list[tuple[str, int | None]]:
        """Return the `(component, port)` whose outputs `record_attribute` holds.

        The port is `None` for an attribute without one.
        """
        return [
            (ctype, col.port)
            for ctype, columns in self._columns.items()
            for col in columns
            if col.output
            and col.record == record_attribute
            and self._holds(ctype, col.record)
        ]

    @property
    def snapshot_axis(self) -> str:
        """The `dim_snapshot` view name, the record's whole snapshot axis.

        One column, `snapshot`. Created lazily like the others.
        """
        view = "dim_snapshot"
        with self.lock:
            if view not in self._views:
                relation = self._record.dimensions["snapshot"]
                with corrupt("the snapshot axis"):
                    relation.project(self._timestep_sql()).create_view(view)
                self._views.add(view)
        return view

    def _timestep_sql(self) -> str:
        """Return the `snapshot` column of the axis, unpacked from the struct."""
        return "snapshot.timestep AS snapshot"

    @property
    def snapshot_weightings(self) -> str:
        """The `snapshot_weightings` view name.

        Columns `period`, `snapshot`, `objective`, `generators`, `stores`, one
        row per snapshot. `period` is NULL on a single-period record.
        """
        view = "snapshot_weightings"
        with self.lock:
            if view not in self._views:
                axis = self._frame(
                    f"{_INTERNAL_PREFIX}snapshot",
                    self._record.dimensions,
                    "snapshot",
                    "SELECT snapshot",
                )
                period = (
                    "CAST(a.snapshot.period AS BIGINT)"
                    if self.multi_period
                    else "NULL::BIGINT"
                )
                joins, weights = [], []
                for column in _WEIGHTINGS:
                    attribute = f"snapshot_weighting_{column}"
                    raw = self._frame(
                        f"{_INTERNAL_PREFIX}{attribute}",
                        self._record.attributes,
                        attribute,
                        "SELECT snapshot, value",
                        key=("snapshot",),
                        label=attribute,
                    )
                    joins.append(
                        f"LEFT JOIN {raw} {column} ON {column}.snapshot = a.snapshot"
                    )
                    default = self._record.schema.attributes[attribute].default
                    # The record omits no weighting row, so this is only a guard.
                    fallback = 1.0 if default is None else default
                    weights.append(
                        f"CAST(COALESCE({column}.value, {_literal(fallback)}) "
                        f"AS DOUBLE) AS {column}"
                    )
                kind = self._null_types["snapshot"]
                snapshot = f"CAST(a.snapshot.timestep AS {kind}) AS snapshot"
                self._create(
                    view,
                    f"SELECT {period} AS period, {snapshot}, {', '.join(weights)} "  # noqa: S608
                    f"FROM {axis} a {' '.join(joins)}",
                )
        return view

    @property
    def period_weightings(self) -> str:
        """The `period_weightings` view name: `period`, `objective`, `years`.

        Empty on a single-period record.
        """
        view = "period_weightings"
        with self.lock:
            if view not in self._views:
                axis = self._frame(
                    f"{_INTERNAL_PREFIX}period",
                    self._record.dimensions,
                    "period",
                    "SELECT period",
                )
                objective = self._frame(
                    f"{_INTERNAL_PREFIX}period_weighting_objective",
                    self._record.attributes,
                    "period_weighting_objective",
                    "SELECT period, value",
                )
                years = self._frame(
                    f"{_INTERNAL_PREFIX}period_weighting_years",
                    self._record.attributes,
                    "period_weighting_years",
                    "SELECT period, value",
                )
                self._create(
                    view,
                    "SELECT CAST(a.period AS BIGINT) AS period, "  # noqa: S608
                    "CAST(o.value AS DOUBLE) AS objective, "
                    "CAST(y.value AS DOUBLE) AS years "
                    f"FROM {axis} a LEFT JOIN {objective} o ON o.period = a.period "
                    f"LEFT JOIN {years} y ON y.period = a.period",
                )
        return view

    @property
    def scenario_weightings(self) -> str:
        """The `scenario_weightings` view name: `scenario`, `weight`.

        The weight is the `scenario_weight` attribute over the `scenario`
        dimension. Empty on a deterministic record.
        """
        view = "scenario_weightings"
        with self.lock:
            if view not in self._views:
                axis = self._frame(
                    f"{_INTERNAL_PREFIX}scenario",
                    self._record.dimensions,
                    "scenario",
                    "SELECT scenario",
                )
                weights = self._frame(
                    f"{_INTERNAL_PREFIX}scenario_weight",
                    self._record.attributes,
                    "scenario_weight",
                    "SELECT scenario, value",
                )
                self._create(
                    view,
                    "SELECT CAST(a.scenario AS VARCHAR) AS scenario, "  # noqa: S608
                    "CAST(w.value AS DOUBLE) AS weight "
                    f"FROM {axis} a LEFT JOIN {weights} w ON w.scenario = a.scenario",
                )
        return view

    @property
    def network_meta(self) -> str:
        """The `network_meta` view name, one row of the network-level facts.

        `objective`, `objective_constant`, `solved`, `multi_period`,
        `period_count` and `scenario_count`.
        """
        view = "network_meta"
        with self.lock:
            if view not in self._views:
                meta = self.meta
                self._create(
                    view,
                    f"SELECT CAST({_nullable(meta.objective)} AS DOUBLE) AS objective, "
                    f"CAST({_nullable(meta.objective_constant)} AS DOUBLE) "
                    "AS objective_constant, "
                    f"{_literal(meta.solved)} AS solved, "
                    f"{_literal(meta.multi_period)} AS multi_period, "
                    f"CAST({len(meta.periods)} AS BIGINT) AS period_count, "
                    f"CAST({len(meta.scenarios)} AS BIGINT) AS scenario_count",
                )
        return view

    @property
    def network_metadata(self) -> str:
        """The `network_metadata` view name, one row per top-level `n.meta` key.

        `key` is the key, `value` its value serialised as JSON, so a nested
        value is reachable with DuckDB's JSON functions. An empty meta is the
        view with zero rows.
        """
        view = "network_metadata"
        with self.lock:
            if view not in self._views:
                meta = self._record.schema.meta.get("meta") or {}
                parts = [
                    f"SELECT {_literal(key)} AS key, "
                    f"CAST({_literal(json.dumps(value))} AS JSON) AS value"
                    for key, value in meta.items()
                ] or [
                    (
                        "SELECT CAST(NULL AS VARCHAR) AS key, "
                        "CAST(NULL AS JSON) AS value WHERE FALSE"
                    )
                ]
                self._create(view, " UNION ALL ".join(parts))
        return view

    @cached_property
    def meta(self) -> RecordMeta:
        """The network-level facts, read once from the manifest and axis frames."""
        with self.lock:
            return self._read_meta()

    def _read_meta(self) -> RecordMeta:
        record = self._record
        attributes = record.schema.meta.get("attributes") or {}
        periods: tuple[PeriodWeighting, ...] = ()
        if self.multi_period:
            rows = self._read(
                f'SELECT period, objective, years FROM "{self.period_weightings}" '  # noqa: S608
                "ORDER BY period"
            ).itertuples(index=False)
            periods = tuple(
                PeriodWeighting(int(p), float(o), float(y)) for p, o, y in rows
            )
        rows = self._read(
            f'SELECT scenario, weight FROM "{self.scenario_weightings}" '  # noqa: S608
            "ORDER BY scenario"
        ).itertuples(index=False)
        scenarios = tuple(ScenarioWeight(str(s), float(w)) for s, w in rows)
        return RecordMeta(
            objective=_optional_float(attributes.get("_objective"), "its objective"),
            objective_constant=_optional_float(
                attributes.get("_objective_constant"), "its objective constant"
            ),
            periods=periods,
            scenarios=scenarios,
            multi_period=self.multi_period,
        )

    # -- internals ----------------------------------------------------------

    def _owner(self, component: str) -> str:
        """Return the dimension whose members `component`'s rows are.

        That is `entity` or its own.
        """
        return _OWN_DIMENSION.get(component, "entity")

    def _holds(self, component: str, record: str) -> bool:
        """Whether the record declares attribute `record` over `component`'s members."""
        spec = self._record.schema.attributes.get(record)
        owner = None if spec is None else _attribute_owner(spec)
        # A port is an entity's, so connection attributes belong to entity types.
        return {"connection": "entity"}.get(owner or "", owner) == self._owner(
            component
        )

    def _default(self, spec: AttributeSpec | PropertySpec, component: str) -> Any:
        """Return the spec's default for `component`.

        It is `default_by` over the plain default.
        """
        by_type = spec.default_by.get("entity.ctype") or {}
        return by_type.get(component, spec.default)

    def _entities(self) -> str:
        """Return the internal view of the `entity` properties.

        It comes with the dimension's order.
        """
        return self._frame(
            f"{_INTERNAL_PREFIX}entity",
            self._record.properties,
            "entity",
            "SELECT *, row_number() OVER () AS _member_order",
        )

    def _connections(self) -> str:
        """Return the internal view of the `connection` properties.

        Its columns are `connection` and `bus`.
        """
        return self._frame(
            f"{_INTERNAL_PREFIX}connection", self._record.properties, "connection"
        )

    def _attribute_frame(self, record: str) -> str:
        """Return the internal view of attribute `record`'s long relation."""
        spec = self._record.schema.attributes[record]
        owner = _attribute_owner(spec)
        key: tuple[str, ...] = ()
        if owner is not None and "snapshot" not in spec.dims:
            key = (owner, "scenario") if "scenario" in spec.dims else (owner,)
        return self._frame(
            f"{_INTERNAL_PREFIX}at_{record}",
            self._record.attributes,
            record,
            key=key,
            label=record,
        )

    def _port_labels(self) -> tuple[str, ...]:
        with corrupt("its ports"):
            rows = (
                self._record.properties["connection"]
                .project("connection.port AS port")
                .distinct()
                .order("port")
                .fetchall()
            )
        return tuple(str(row[0]) for row in rows if row[0] is not None) or ("0",)

    def _connected_types(self) -> frozenset[str]:
        with corrupt("its connections"):
            rows = self.con.execute(
                f"SELECT DISTINCT e.ctype FROM {self._connections()} c "  # noqa: S608
                f"JOIN {self._entities()} e ON e.entity = c.connection.entity"
            ).fetchall()
        return frozenset(str(row[0]) for row in rows) & self.components

    def close(self) -> None:
        """Close the record's workspace, and with it the shared connection."""
        close_datarecord(self._record)

    def _read(self, sql: str) -> pd.DataFrame:
        """Run `sql` on the shared connection.

        It is for the facts the views themselves need.
        """
        try:
            return self.con.execute(sql).fetchdf()
        except Exception as exc:
            raise read_error(exc, "the record could not be queried") from exc

    def _create(self, view: str, sql: str) -> None:
        with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} view"):
            self.con.execute(f"CREATE OR REPLACE VIEW {_quoted(view)} AS {sql}")
        self._views.add(view)

    def _frame(
        self,
        view: str,
        source: Mapping[str, object],
        name: str,
        select: str = "SELECT *",
        tail: str = "",
        *,
        key: tuple[str, ...] = (),
        label: str = "",
    ) -> str:
        """Return the quoted internal view `view` over a record frame, made once.

        A frame without a timestep column scales with the entities, not the
        snapshots, so it is copied into a table: DuckDB would otherwise
        re-bind the record's relation tree at every reference, which costs a
        statistics query most of its time. The frame is `source[name]`, read
        only to make the view, as building a relation is slow too.

        With `key`, the frame is refused unless it has one row per key; `label`
        names the record table in that error.
        """
        if view not in self._internal:
            native = cast("DuckDBPyRelation", source[name])
            raw = f"{view}_raw"
            with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} frame"):
                if "snapshot" in native.columns:
                    native.create_view(raw)
                else:
                    native.create(raw)
                self.con.execute(
                    f"CREATE OR REPLACE VIEW {_quoted(view)} AS "
                    f"{select} FROM {_quoted(raw)} {tail}"
                )
                if key:
                    self._require_unique(raw, key, label)
            self._internal.add(view)
        return _quoted(view)

    def _require_unique(self, raw: str, key: tuple[str, ...], label: str) -> None:
        """Refuse the frame `raw` if two of its rows share one `key`."""
        columns = ", ".join(_quoted(c) for c in key)
        row = self.con.execute(
            f"SELECT {columns} FROM {_quoted(raw)} "  # noqa: S608
            f"GROUP BY {columns} HAVING count(*) > 1 LIMIT 1"
        ).fetchone()
        if row is not None:
            msg = (
                f"the stored record is malformed: table '{label}' has more than "
                f"one row for {dict(zip(key, row, strict=True))}"
            )
            raise CorruptRecordError(msg)

    def _snapshot_count(self) -> int:
        relation = self._record.dimensions["snapshot"]
        with corrupt("the snapshot axis"):
            rows = relation.aggregate("count(*) AS n").fetchall()
        return int(rows[0][0]) if rows else 0

    def table_fields(self, component: str) -> list[TableField]:
        """Return the columns of `component`'s complete table, buses first, own last.

        Raises `ComponentNotFoundError` for a type the record does not hold.
        """
        if component not in self.components or component not in self._known:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        with self.lock:
            if component not in self._table_fields:
                self._table_fields[component] = self._find_table_fields(component)
            return self._table_fields[component]

    def _find_table_fields(self, component: str) -> list[TableField]:
        defaults = self._defaults[component]
        owner = self._owner(component)
        present = set(self.con.table(self._members(component).strip('"')).columns)
        columns = {col.pypsa: col for col in self._columns[component]}
        used = self._ports_by_type().get(component, set())
        held = self._held_records(component)
        properties = self._record.schema.properties[owner]
        buses: list[tuple[int, TableField]] = []
        registry: list[TableField] = []
        for pcol in defaults.index:
            if pcol == "name" or pcol.endswith("_piecewise_opt"):
                continue
            col = columns.get(pcol) or _Column(pcol, pcol, None, output=False)
            # Ports 0 and 1 always show, a higher one only when the type uses it.
            if col.port is not None and col.port > 1 and col.port not in used:
                continue
            status = str(defaults.loc[pcol, "status"])
            group = "result" if status.startswith("Output") else "input"
            if col.record == "bus" and col.port is not None:
                field = self._table_field(component, col, group, "bus")
                buses.append((col.port, field))
            elif pcol in present and pcol in properties and not col.output:
                registry.append(self._table_field(component, col, group, "property"))
            else:
                spec = self._record.schema.attributes.get(col.record)
                if (
                    spec is None
                    or not self._holds(component, col.record)
                    or ("connection" in spec.dims) != (col.port is not None)
                    # A solved record omits outputs that equal their default.
                    or (
                        col.output
                        and (
                            "snapshot" in spec.dims
                            or (col.record not in held and not self.meta.solved)
                        )
                    )
                ):
                    continue
                registry.append(self._table_field(component, col, group, "attribute"))
        # A type with its own dimension keeps its own columns as properties too.
        own_properties = sorted(properties) if owner != "entity" else []
        own: list[TableField] = []
        for name in dict.fromkeys((*self._custom[component], *own_properties)):
            if name in defaults.index:
                continue
            col = _Column(name, name, None, output=False)
            if name in present and name in properties:
                own.append(self._table_field(component, col, "own", "property"))
            elif name in self._record.schema.attributes and self._holds(
                component, name
            ):
                own.append(self._table_field(component, col, "own", "attribute"))
        return [*(f for _, f in sorted(buses, key=lambda b: b[0])), *registry, *own]

    def _table_field(
        self,
        component: str,
        col: _Column,
        group: Literal["input", "result", "own"],
        source: Literal["property", "bus", "attribute"],
    ) -> TableField:
        """Return one field, unit and description from pypsa, else the record."""
        schema = self._record.schema
        spec: AttributeSpec | PropertySpec | None = None
        if source == "property":
            spec = schema.properties[self._owner(component)][col.pypsa]
        elif source == "attribute":
            spec = schema.attributes[col.record]
        defaults = self._defaults[component]
        registry: Any = defaults.loc[col.pypsa] if col.pypsa in defaults.index else None
        dtype = "VARCHAR" if spec is None else _duckdb_type(spec.dtype)
        # Types share a spec by name, so an own column can meet another type's.
        if group == "own" and any(
            col.record in ct.defaults.index for ct in all_components.values()
        ):
            spec = None
        default = None if spec is None else self._default(spec, component)
        if default is None and registry is not None:
            default = _registry_value(registry.get("default"), dtype)
        if isinstance(default, float) and math.isnan(default):
            default = None
        # The record keeps one spec per name, so its text may be another type's.
        if registry is None:
            unit = None if spec is None else spec.unit
            description = None if spec is None else spec.description or None
        else:
            unit = _registry_text(registry.get("unit"))
            description = self._registry_description(component, col.pypsa)
        return TableField(
            col.pypsa,
            dtype,
            group,
            unit or None,
            description,
            default,
            source,
            col.record,
            col.port,
        )

    def _held_records(self, component: str) -> set[str]:
        """Return the attributes with a row for one of `component`'s type."""
        with corrupt(f"the {component} attributes"):
            # `flags(ctype=...)` refuses labels outside the entity dimension.
            if component in _OWN_DIMENSION:
                return set(self._record.flags())
            return set(self._record.flags(ctype=component))

    def _members(self, component: str) -> str:
        """Return the view of `component`'s members, or of all entity members."""
        owner = self._owner(component)
        if owner == "entity":
            return self._entities()
        return self._frame(
            f"{_INTERNAL_PREFIX}own_{owner}",
            self._record.properties,
            owner,
            "SELECT *, row_number() OVER () AS _member_order",
        )

    def member_source(self, component: str) -> tuple[str, str, str | None]:
        """Return `(view, name column, ctype filter)` of `component`'s members."""
        owner = self._owner(component)
        with self.lock:
            view = self._members(component)
        return view, owner, component if owner == "entity" else None

    def scenario_source(self) -> str | None:
        """Return the view of the scenarios, `None` on a deterministic record."""
        with self.lock:
            return self._scenarios() if self._stochastic else None

    def attribute_source(self, record: str) -> tuple[str, str, set[str]]:
        """Return `(view, owner dimension, columns)` of attribute `record`'s frame."""
        with self.lock:
            frame = self._attribute_frame(record)
            present = set(self.con.table(frame.strip('"')).columns)
        owner = _attribute_owner(self._record.schema.attributes[record])
        return frame, cast("str", owner), present

    def connection_source(self) -> str:
        """Return the view of the connections, columns `connection` and `bus`."""
        with self.lock:
            return self._connections()

    def _static_sql(self, component: str) -> str:
        """Return the `static_<component>` select.

        It covers members, properties and attributes.
        """
        schema = self._record.schema
        owner = self._owner(component)
        members = self._members(component)
        defaults = self._defaults[component]
        wanted = set(defaults.index) | set(self._custom[component])
        if owner != "entity":
            # An own dimension keeps its custom columns as properties, unlisted.
            wanted |= set(schema.properties[owner])
        present = set(self.con.table(members.strip('"')).columns)
        where = f"WHERE t0.ctype = {_literal(component)}" if owner == "entity" else ""
        fan = f"CROSS JOIN {self._scenarios()} s" if self._stochastic else ""
        scenario_column = "s.scenario" if self._stochastic else "NULL::VARCHAR"
        base = (
            f"SELECT t0.*, {scenario_column} AS scenario FROM {members} t0 {fan} "  # noqa: S608
            f"{where}"
        )
        cells: dict[str, str] = {}
        for column in present - {owner, "ctype", "_member_order"}:
            if column not in wanted:
                continue
            value = f"t.{_quoted(column)}"
            prop = schema.properties[owner].get(column)
            default = self._default(prop, component) if prop is not None else None
            if default is None and column == "carrier" and "carrier" in defaults.index:
                default = defaults.loc["carrier", "default"]
            if default is not None:
                value = f"COALESCE({value}, {_literal(default)})"
            cells[column] = f"{value} AS {_quoted(column)}"
        joins = []
        for i, (pcol, spec) in enumerate(self._static_attributes(component)):
            frame = self._attribute_frame(pcol)
            on = f"a{i}.{_quoted(owner)} = t.{_quoted(owner)}"
            if "scenario" in spec.dims:
                on += f" AND (a{i}.scenario IS NULL OR a{i}.scenario = t.scenario)"
            joins.append(f"LEFT JOIN {frame} a{i} ON {on}")
            value = f"CAST(a{i}.value AS {_duckdb_type(spec.dtype)})"
            default = self._default(spec, component)
            if default is not None:
                value = f"COALESCE({value}, {_literal(default)})"
            cells[pcol] = f"{value} AS {_quoted(pcol)}"
        # Registry order, then custom columns, `carrier` last: stable across runs.
        order = [
            c
            for c in (*defaults.index, *self._custom[component], *sorted(wanted))
            if c != "carrier"
        ]
        order = [c for c in dict.fromkeys(order) if c in cells]
        select = [f"t.{_quoted(owner)} AS name"]
        select += [cells[c] for c in (*order, "carrier") if c in cells]
        if self._stochastic:
            select.append("t.scenario AS scenario")
        # Keeps the record's own member order, which a join would not.
        return (
            f"SELECT {', '.join(select)} FROM ({base}) t {' '.join(joins)} "  # noqa: S608
            "ORDER BY t._member_order, t.scenario"
        )

    def _scenarios(self) -> str:
        return self._frame(
            f"{_INTERNAL_PREFIX}scenario_dim", self._record.dimensions, "scenario"
        )

    def _static_attributes(self, component: str) -> list[tuple[str, AttributeSpec]]:
        """Return the input attributes `component` holds once per member.

        That is per member, not per snapshot.
        """
        found = []
        for col in self._columns[component]:
            if (
                col.output
                or col.port is not None
                or not self._holds(component, col.record)
            ):
                continue
            spec = self._record.schema.attributes[col.record]
            if "snapshot" in spec.dims or "connection" in spec.dims:
                continue
            found.append((col.pypsa, spec))
        return found

    def _long_view(self, prefix: str, attribute: str) -> str:
        if not attribute.isidentifier():
            msg = f"Attribute '{attribute}' is not a valid view name"
            raise RecordReadError(msg)
        view = f"{prefix}_{attribute}"
        with self.lock:
            if view not in self._views:
                self._build_long_view(view, prefix, attribute)
        return view

    def _build_long_view(self, view: str, prefix: str, attribute: str) -> None:
        output = prefix == "output"
        # (record attribute, port) address to the types it holds `attribute` for.
        addresses: dict[tuple[str, int | None], list[str]] = {}
        for ctype, columns in self._columns.items():
            for col in columns:
                if (
                    col.pypsa == attribute
                    and col.output == output
                    and self._holds(ctype, col.record)
                ):
                    addresses.setdefault((col.record, col.port), []).append(ctype)
        parts = [
            self._long_part(attribute, record, port, types)
            for (record, port), types in addresses.items()
        ] or [self._empty_long(attribute)]
        self._create(view, " UNION ALL ".join(parts))

    @property
    def _null_types(self) -> dict[str, str]:
        return {
            "bus": "VARCHAR",
            "snapshot": "TIMESTAMP" if self.snapshot_is_timestamp else "BIGINT",
            "period": "BIGINT",
            "scenario": "VARCHAR",
            "breakpoint": "DOUBLE",
        }

    def _empty_long(self, attribute: str) -> str:
        nulls = self._null_types
        cols = ", ".join(
            "CAST(NULL AS DOUBLE) AS value"
            if c == "value"
            else f"CAST({_literal(attribute)} AS VARCHAR) AS attribute"
            if c == "attribute"
            else f"CAST(NULL AS {nulls.get(c, 'VARCHAR')}) AS {c}"
            for c in LONG_COLUMNS
        )
        return f"SELECT {cols} WHERE FALSE"

    def _long_part(
        self, attribute: str, record: str, port: int | None, types: list[str]
    ) -> str:
        """One select of a long view: `record`'s rows of `types`, as `LONG_COLUMNS`."""
        spec = self._record.schema.attributes[record]
        owner = _attribute_owner(spec)
        if owner is None:
            msg = f"Attribute '{record}' is not declared over one dimension"
            raise CorruptRecordError(msg)
        frame = self._attribute_frame(record)
        present = set(self.con.table(frame.strip('"')).columns)
        joins = ""
        name = f"t.{_quoted(owner)}"
        bus = "CAST(NULL AS VARCHAR)"
        if owner == "connection":
            name = "t.connection.entity"
            bus = "c.bus"
            joins = (
                f" JOIN {self._connections()} c ON c.connection = t.connection"
                f" JOIN {self._entities()} e ON e.entity = t.connection.entity "
                f"AND e.ctype IN ({', '.join(_literal(t) for t in types)})"
            )
            if port is not None:
                joins += f" AND t.connection.port = {port}"
        elif owner == "entity":
            joins = (
                f" JOIN {self._entities()} e ON e.entity = t.entity "
                f"AND e.ctype IN ({', '.join(_literal(t) for t in types)})"
            )

        snapshot, period = self._time_columns(present)
        select = [
            f"{name} AS name",
            f"{bus} AS bus",
            snapshot,
            period,
            self._column(present, "scenario", "scenario"),
            f"CAST({_literal(attribute)} AS VARCHAR) AS attribute",
            self._column(present, "breakpoint", "breakpoint"),
            "TRY_CAST(t.value AS DOUBLE) AS value",
        ]
        return f"SELECT {', '.join(select)} FROM {frame} t{joins}"  # noqa: S608

    def _column(self, present: set[str], source: str, target: str) -> str:
        """Select `t.source` as `target`, NULL when the frame lacks it."""
        kind = self._null_types[target]
        if source in present:
            return f"CAST(t.{source} AS {kind}) AS {target}"
        return f"CAST(NULL AS {kind}) AS {target}"

    def _time_columns(self, present: set[str]) -> tuple[str, str]:
        """Return the `snapshot` and `period` selects of a frame `t`."""
        if "snapshot" not in present:
            return (
                self._column(present, "snapshot", "snapshot"),
                self._column(present, "period", "period"),
            )
        kind = self._null_types["snapshot"]
        snapshot = f"CAST(t.snapshot.timestep AS {kind}) AS snapshot"
        period = (
            "CAST(t.snapshot.period AS BIGINT) AS period"
            if self.multi_period
            else self._column(present, "period", "period")
        )
        return snapshot, period

    def _series_sql(self, record: str) -> str:
        spec = self._record.schema.attributes.get(record)
        owner = None if spec is None else _attribute_owner(spec)
        if owner is None:
            nulls = self._null_types
            return (
                "SELECT CAST(NULL AS VARCHAR) AS name, CAST(NULL AS BIGINT) AS port, "
                "CAST(NULL AS VARCHAR) AS scenario, "
                f"CAST(NULL AS {nulls['snapshot']}) AS snapshot, "
                "CAST(NULL AS BIGINT) AS period, CAST(NULL AS DOUBLE) AS value "
                "WHERE FALSE"
            )
        frame = self._attribute_frame(record)
        present = set(self.con.table(frame.strip('"')).columns)
        name, port = f"t.{_quoted(owner)}", "NULL"
        if owner == "connection":
            name, port = "t.connection.entity", "t.connection.port"
        snapshot, period = self._time_columns(present)
        return (
            f"SELECT {name} AS name, CAST({port} AS BIGINT) AS port, "  # noqa: S608
            f"{self._column(present, 'scenario', 'scenario')}, {snapshot}, {period}, "
            f"TRY_CAST(t.value AS DOUBLE) AS value FROM {frame} t"
        )
