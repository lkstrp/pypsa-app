"""The complete table of one component type, against PyPSA's own table."""

from __future__ import annotations

import math
import shutil
import threading
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from recordstats import ComponentNotFoundError
from recordstats.cache import RecordCache
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import (
    dispatch_network,
    exportable,
    solved,
    write_record_dir,
)
from tests.support.record_queries import in_threads

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats import ComponentPage, RecordReader
    from tests.recordstats.fixtures import FixtureStore

EVERY_TYPE = (
    "Bus",
    "Carrier",
    "Generator",
    "GlobalConstraint",
    "Line",
    "LineType",
    "Link",
    "Load",
    "Process",
    "ShuntImpedance",
    "StorageUnit",
    "Store",
    "SubNetwork",
    "Transformer",
    "TransformerType",
)

# The columns PyPSA's table has and the complete table lacks, since the record
# holds no rows of them for the type.
_COSTS_IN_PIECES = {"capital_cost_piecewise_opt"}
PYPSA_ONLY: dict[str, set[str]] = {
    "Bus": {"control", "generator", "sub_network"},
    "Generator": _COSTS_IN_PIECES,
    "Line": {*_COSTS_IN_PIECES, "v_nom"},
    "Link": _COSTS_IN_PIECES,
    "Process": _COSTS_IN_PIECES,
    "ShuntImpedance": {"v_nom"},
    "StorageUnit": _COSTS_IN_PIECES,
    "Store": _COSTS_IN_PIECES,
}


def every_type_network(*, scenarios: bool = False) -> pypsa.Network:
    """The solved dispatch network with every type, optionally over two scenarios."""
    n = dispatch_network()
    n.add("Process", "proc1", bus0="a0", bus1="h0", bus2="a1", p_nom=1.0)
    n.add("ShuntImpedance", "shunt1", bus="a0", g=0.1)
    n.add("LineType", "my line", f_nom=50.0, r_per_length=0.1, x_per_length=0.2)
    n.add("TransformerType", "my trafo", f_nom=50.0, s_nom=100.0, vsc=10.0)
    if scenarios:
        n.set_scenarios({"low": 0.5, "high": 0.5})
        n.c.generators.static.loc[("high", "wind1"), "marginal_cost"] = 3.0
        n.c.loads.dynamic.p_set[("high", "load_a2")] *= 2
        solved(n)
        # PyPSA cannot solve a global constraint over scenarios, so add it after.
        n.add("GlobalConstraint", "co2", sense="<=", constant=1e9)
    else:
        n.add("GlobalConstraint", "co2", sense="<=", constant=1e9)
        solved(n)
    return exportable(n)


@pytest.fixture(scope="module")
def network() -> pypsa.Network:
    return every_type_network()


@pytest.fixture(scope="module")
def path(network: pypsa.Network, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("component_table") / "record"
    write_record_dir(network, out)
    return out


def everything(reader: RecordReader, ctype: str) -> ComponentPage:
    return reader.component_page(ctype, offset=0, limit=1_000_000)


def column(page: ComponentPage, name: str) -> list[object]:
    index = [c.name for c in page.columns].index(name)
    return [row[index] for row in page.rows]


def _missing(value: object) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def _same(ours: object, theirs: object) -> bool:
    if _missing(ours) or _missing(theirs):
        return _missing(ours) and _missing(theirs)
    if isinstance(theirs, float):
        return ours == pytest.approx(theirs, rel=1e-6, abs=1e-9)
    return ours == theirs


def stored_static(n: pypsa.Network, ctype: str) -> pd.DataFrame:
    """PyPSA's table of `ctype`, without the standard types no record stores."""
    static = n.components[ctype].static
    if ctype not in ("LineType", "TransformerType"):
        return static
    standard = pypsa.Network().components[ctype].static.index
    return static[~static.index.get_level_values(-1).isin(standard)]


def assert_parity(
    reader: RecordReader,
    n: pypsa.Network,
    ctype: str,
    pypsa_only: dict[str, set[str]] = PYPSA_ONLY,
) -> None:
    """Every shared column equals PyPSA's, series cells apart."""
    static = stored_static(n, ctype)
    page = everything(reader, ctype)
    keys = [str(k[-1] if isinstance(k, tuple) else k) for k in static.index]
    scenarios = static.index.nlevels > 1
    # PyPSA keeps one SubNetwork row in a network with scenarios.
    by_name = ctype == "SubNetwork" and bool(n.has_scenarios)
    if by_name:
        assert set(page.names) == set(keys)
    else:
        assert page.total == len(static)
        assert sorted(page.names) == sorted(keys)
    names = [c.name for c in page.columns]
    assert set(static.columns) - set(names) == pypsa_only.get(ctype, set())
    assert set(names) <= set(static.columns)

    labels = page.scenarios or [None] * len(page.names)
    assert (page.scenarios is not None) == bool(n.has_scenarios)
    rows = {
        (str(k[0]) if scenarios else None, name): position
        for position, (k, name) in enumerate(zip(static.index, keys, strict=True))
    }
    unused = _unused_ports(n, ctype)
    wrong = []
    for position, name in enumerate(page.names):
        row = rows[None if by_name else labels[position], name]
        for i, col in enumerate(names):
            marked = position in page.series.get(col, [])
            varying = n.components[ctype].dynamic.get(col)
            if marked != (varying is not None and static.index[row] in varying.columns):
                wrong.append((name, col, "series" if marked else "no series"))
            if marked:
                continue
            ours, theirs = page.rows[position][i], static[col].iloc[row]
            if _same(ours, theirs):
                continue
            # PyPSA may hold NaN on a port the link does not use.
            if _missing(theirs) and col in unused.get(name, ()):
                continue
            wrong.append((name, col, ours, theirs))
    assert not wrong, f"{ctype} (scenarios={scenarios}): {wrong[:10]}"


def _unused_ports(n: pypsa.Network, ctype: str) -> dict[str, set[str]]:
    """The per-port columns of each link or process port that has no bus."""
    if ctype not in ("Link", "Process"):
        return {}
    static = n.components[ctype].static
    ports = [c[3:] for c in static.columns if c.startswith("bus") and c[3:] > "1"]
    found: dict[str, set[str]] = {}
    for key, row in static.iterrows():
        name = str(key[-1] if isinstance(key, tuple) else key)
        for port in ports:
            if not row[f"bus{port}"]:
                found.setdefault(name, set()).update(
                    {f"efficiency{port}", f"rate{port}", f"delay{port}"}
                )
    return found


@pytest.mark.parametrize("ctype", EVERY_TYPE)
def test_the_table_equals_pypsas_own(
    cache: RecordCache, path: Path, network: pypsa.Network, ctype: str
) -> None:
    with cache.open(path) as reader:
        assert_parity(reader, network, ctype)


@pytest.fixture(scope="module")
def stochastic(tmp_path_factory: pytest.TempPathFactory) -> tuple[pypsa.Network, Path]:
    n = every_type_network(scenarios=True)
    out = tmp_path_factory.mktemp("component_table_scenarios") / "record"
    write_record_dir(n, out)
    return n, out


@pytest.mark.parametrize("ctype", EVERY_TYPE)
def test_a_table_with_scenarios_equals_pypsas_own(
    cache: RecordCache, stochastic: tuple[pypsa.Network, Path], ctype: str
) -> None:
    n, out = stochastic
    with cache.open(out) as reader:
        assert_parity(reader, n, ctype)


def test_each_scenario_row_has_its_own_values(
    cache: RecordCache, stochastic: tuple[pypsa.Network, Path]
) -> None:
    with cache.open(stochastic[1]) as reader:
        wind = reader.component_page(
            "Generator",
            offset=0,
            limit=9,
            name_eq="wind1",
            sort_by="marginal_cost",
        )

    assert wind.scenarios == ["low", "high"]
    assert column(wind, "marginal_cost") == [1.0, 3.0]


# PyPSA keeps `obj` of this network.
EUR_PYPSA_ONLY = PYPSA_ONLY | {"SubNetwork": {"obj"}}


@group_of("eur_validator")
@pytest.mark.parametrize("ctype", EVERY_TYPE)
def test_the_table_of_eur_validator_equals_pypsas_own(
    stats_fixtures: FixtureStore, ctype: str
) -> None:
    member = stats_fixtures.get("eur_validator").members[0]
    if stored_static(member.network, ctype).empty:
        pytest.skip(f"eur_validator has no {ctype}")
    reader = stats_fixtures.reader(member)
    assert_parity(reader, member.network, ctype, EUR_PYPSA_ONLY)


def mixed_network() -> pypsa.Network:
    """Two buses, three generators, links of two and three ports, unsolved."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", ["north", "south", "heat"], carrier="AC")
    n.add(
        "Generator",
        ["hourly", "flat", "zero"],
        bus=["north", "south", "south"],
        p_nom=[10.0, 20.0, 5.0],
    )
    n.c.generators.static.loc["flat", "marginal_cost"] = 7.0
    n.c.generators.dynamic.marginal_cost = pd.DataFrame(
        {"hourly": [1.0, 2.0], "zero": [0.0, 0.0]}, index=n.snapshots
    )
    n.c.generators.static["p_nom_max"] = [100.0, float("inf"), 50.0]
    n.c.generators.static["Rating"] = [3.0, 1.0, float("nan")]
    n.c.generators.static["name_"] = ["a[1]", "B", "c"]
    n.add("Link", "two", bus0="north", bus1="south", p_nom=1.0)
    n.add("Link", "three", bus0="north", bus1="south", bus2="heat", p_nom=2.0)
    n.add("Process", "converter", bus0="north", bus1="heat", bus2="south")
    return n


@pytest.fixture(scope="module")
def mixed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("component_table_mixed") / "record"
    write_record_dir(exportable(mixed_network()), out)
    return out


def generators(
    cache: RecordCache, path: Path, **query: object
) -> tuple[list[str], ComponentPage]:
    with cache.open(path) as reader:
        page = reader.component_page("Generator", offset=0, limit=100, **query)
    return page.names, page


def test_a_series_is_marked_and_its_cell_is_empty(
    cache: RecordCache, mixed: Path
) -> None:
    names, page = generators(cache, mixed)

    assert names == ["hourly", "flat", "zero"]
    assert column(page, "marginal_cost") == [None, 7.0, None]
    # A series of only zeros is still a series.
    assert page.series == {"marginal_cost": [0, 2]}


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_series_sort_last_in_both_directions(
    cache: RecordCache, mixed: Path, direction: str
) -> None:
    names, page = generators(cache, mixed, sort_by="marginal_cost", sort_dir=direction)

    assert names == ["flat", "hourly", "zero"]
    assert page.series == {"marginal_cost": [1, 2]}


@pytest.mark.parametrize(
    ("column_name", "direction", "expected"),
    [
        ("Rating", "asc", ["zero", "flat", "hourly"]),
        ("Rating", "desc", ["zero", "hourly", "flat"]),
        ("p_nom_max", "desc", ["flat", "hourly", "zero"]),
        ("name", "desc", ["zero", "hourly", "flat"]),
        ("bus", "asc", ["hourly", "flat", "zero"]),
        ("bus", "desc", ["flat", "zero", "hourly"]),
        ("no such column", "desc", ["hourly", "flat", "zero"]),
    ],
)
def test_sorting_puts_empty_cells_first_and_keeps_ties_in_network_order(
    cache: RecordCache,
    mixed: Path,
    column_name: str,
    direction: str,
    expected: list[str],
) -> None:
    names, _ = generators(cache, mixed, sort_by=column_name, sort_dir=direction)

    assert names == expected


def test_a_page_holds_its_slice_and_counts_every_match(
    cache: RecordCache, mixed: Path
) -> None:
    with cache.open(mixed) as reader:
        page = reader.component_page("Generator", offset=2, limit=5)
        past = reader.component_page("Generator", offset=7, limit=5)

    assert (page.names, page.total) == (["zero"], 3)
    assert page.series == {"marginal_cost": [0]}
    assert (past.names, past.rows, past.series, past.total) == ([], [], {}, 3)


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("SOUTH", ["flat", "zero"]),
        ("A[1]", ["hourly"]),
        ("hour", ["hourly"]),
        ("100", ["hourly"]),
        # Only a series cell holds this, and it matches nothing.
        ("2.0", []),
        ("%", []),
    ],
)
def test_search_reads_the_name_and_every_cell_as_text(
    cache: RecordCache, mixed: Path, search: str, expected: list[str]
) -> None:
    names, page = generators(cache, mixed, search=search)

    assert names == expected
    assert page.total == len(expected)


def test_searching_a_bus_finds_the_attached_components(
    cache: RecordCache, mixed: Path
) -> None:
    with cache.open(mixed) as reader:
        links = reader.component_page("Link", offset=0, limit=10, search="heat")

    assert links.names == ["three"]


def test_columns_are_buses_then_the_registry_then_own_ones(
    cache: RecordCache, mixed: Path
) -> None:
    with cache.open(mixed) as reader:
        page = everything(reader, "Link")
        gens = everything(reader, "Generator")

    names = [c.name for c in page.columns]
    assert names[:3] == ["bus0", "bus1", "bus2"]
    assert names.index("carrier") < names.index("efficiency")
    assert column(page, "bus2") == ["", "heat"]
    assert column(page, "efficiency2") == [1.0, 1.0]
    assert [c.name for c in gens.columns if c.group == "own"] == ["Rating", "name_"]
    assert [c.name for c in gens.columns][-2:] == ["Rating", "name_"]


def test_a_higher_port_shows_only_where_the_type_uses_it(
    cache: RecordCache, tmp_path: Path
) -> None:
    n = mixed_network()
    n.remove("Link", "three")
    write_record_dir(exportable(n), tmp_path / "r")

    with cache.open(tmp_path / "r") as reader:
        links = {c.name for c in everything(reader, "Link").columns}
        processes = {c.name for c in everything(reader, "Process").columns}

    assert {"bus0", "bus1", "efficiency"} <= links
    assert not {"bus2", "efficiency2"} & links
    assert {"bus2", "rate2"} <= processes


def test_a_column_says_its_group_type_unit_description_and_default(
    cache: RecordCache, path: Path
) -> None:
    with cache.open(path) as reader:
        columns = {c.name: c for c in everything(reader, "Generator").columns}

    nominal = columns["p_nom_opt"]
    assert (nominal.group, nominal.dtype, nominal.unit) == ("result", "DOUBLE", "MW")
    assert nominal.description
    cost = columns["marginal_cost"]
    assert (cost.group, cost.unit, cost.default) == ("input", "currency/MWh", 0.0)
    assert cost.description
    assert columns["active"].dtype == "BOOLEAN"
    assert columns["build_year"].dtype == "BIGINT"


@pytest.mark.parametrize(
    ("ctype", "name"),
    [
        ("Store", "capital_cost"),
        ("Transformer", "x"),
        ("Line", "capital_cost"),
        ("Link", "efficiency"),
    ],
)
def test_a_shared_column_has_the_unit_and_description_of_its_own_type(
    cache: RecordCache, path: Path, network: pypsa.Network, ctype: str, name: str
) -> None:
    with cache.open(path) as reader:
        found = next(c for c in everything(reader, ctype).columns if c.name == name)

    pypsas = network.components[ctype].defaults.loc[name]
    assert (found.unit, found.description) == (pypsas["unit"], pypsas["description"])


def test_an_own_column_may_have_the_name_of_its_types_dimension(
    cache: RecordCache, tmp_path: Path
) -> None:
    n = mixed_network()
    n.c.carriers.static["carrier"] = [2.0]
    write_record_dir(exportable(n), tmp_path / "r")

    with cache.open(tmp_path / "r") as reader:
        page = everything(reader, "Carrier")

    assert next(c for c in page.columns if c.name == "carrier").group == "own"
    assert column(page, "carrier") == [2.0]


def test_an_own_column_takes_nothing_from_another_types_attribute(
    cache: RecordCache, tmp_path: Path
) -> None:
    n = mixed_network()
    # PyPSA defines `length` for lines only.
    n.c.generators.static["length"] = [0.0, 4.0, 4.0]
    write_record_dir(exportable(n), tmp_path / "r")

    with cache.open(tmp_path / "r") as reader:
        page = everything(reader, "Generator")

    own = next(c for c in page.columns if c.name == "length")
    assert (own.group, own.unit, own.description, own.default) == (
        "own",
        None,
        None,
        None,
    )
    assert column(page, "length") == [0.0, 4.0, 4.0]


def test_an_own_column_takes_nothing_from_another_types_property(
    cache: RecordCache, tmp_path: Path
) -> None:
    n = mixed_network()
    # PyPSA defines `sign` for generators and loads, not for links.
    n.add("Link", "second", bus0="north", bus1="south")
    n.c.links.static["sign"] = [2.0] + [float("nan")] * (len(n.c.links.static) - 1)
    write_record_dir(exportable(n), tmp_path / "r")

    with cache.open(tmp_path / "r") as reader:
        page = everything(reader, "Link")

    own = next(c for c in page.columns if c.name == "sign")
    assert (own.group, own.unit, own.description, own.default) == (
        "own",
        None,
        None,
        None,
    )
    assert column(page, "sign") == [2.0] + [None] * (len(n.c.links.static) - 1)


@pytest.mark.parametrize("scenarios", [False, True])
def test_a_stored_empty_value_is_not_the_default(
    cache: RecordCache, tmp_path: Path, *, scenarios: bool
) -> None:
    n = mixed_network()
    # A Line gives the shared `length` a default.
    n.add("Line", "line", bus0="north", bus1="south", x=0.1)
    n.c.generators.static["length"] = [float("nan"), 4.0, 4.0]
    columns = ["p_nom_max", "marginal_cost", "efficiency"]
    n.c.generators.static.loc["flat", columns] = float("nan")
    if scenarios:
        n.set_scenarios({"low": 0.5, "high": 0.5})
        # Only one scenario is empty, the other holds a number.
        n.c.generators.static.loc[("low", "flat"), columns] = 2.0
    write_record_dir(exportable(n), tmp_path / "r")

    with cache.open(tmp_path / "r") as reader:
        page = everything(reader, "Generator")

    flat = [i for i, name in enumerate(page.names) if name == "flat"]
    # Rows of one name come in the order of the scenario names, high then low.
    expected = [None, 2.0] if scenarios else [None]
    for col in columns:
        assert [column(page, col)[i] for i in flat] == expected, col
    assert column(page, "length")[page.names.index("hourly")] is None


def test_a_network_that_was_not_solved_has_no_optimised_capacity(
    cache: RecordCache, mixed: Path
) -> None:
    _, page = generators(cache, mixed)

    assert "p_nom_opt" not in {c.name for c in page.columns}


def test_an_unknown_type_is_not_found(cache: RecordCache, mixed: Path) -> None:
    with cache.open(mixed) as reader, pytest.raises(ComponentNotFoundError):
        everything(reader, "Store")


def test_a_rewritten_record_shows_the_new_values(
    cache: RecordCache, tmp_path: Path
) -> None:
    n = mixed_network()
    write_record_dir(exportable(n), tmp_path / "r")
    with cache.open(tmp_path / "r") as reader:
        before = column(everything(reader, "Generator"), "p_nom")

    n.c.generators.static["p_nom"] = [1.0, 2.0, 3.0]
    shutil.rmtree(tmp_path / "r")
    write_record_dir(exportable(n), tmp_path / "r")
    with cache.open(tmp_path / "r") as reader:
        after = column(everything(reader, "Generator"), "p_nom")

    assert before == [10.0, 20.0, 5.0]
    assert after == [1.0, 2.0, 3.0]


def test_two_readers_and_eight_threads_give_one_build(
    cache: RecordCache, mixed: Path
) -> None:
    started = threading.Barrier(8)
    seen: list[list[str]] = []

    def work() -> None:
        with cache.open(mixed) as reader:
            started.wait(30)
            seen.append(everything(reader, "Link").names)

    in_threads(*[work] * 8)

    assert seen == [["two", "three"]] * 8
    with cache.open(mixed) as first, cache.open(mixed) as second:
        everything(first, "Link")
        everything(second, "Link")
        assert second.tables.builds["component_Link"] == 1


@pytest.fixture(scope="module")
def many_links(tmp_path_factory: pytest.TempPathFactory) -> Path:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", ["a", "b"])
    n.add("Link", [f"l{i}" for i in range(41_000)], bus0="a", bus1="b", p_nom=1.0)
    out = tmp_path_factory.mktemp("component_table_many") / "record"
    write_record_dir(n, out)
    return out


def second_page(cache: RecordCache, path: Path) -> tuple[ComponentPage, int]:
    with cache.open(path) as reader:
        reader.component_page("Link", offset=0, limit=100)
        page = reader.component_page("Link", offset=100, limit=100)
        return page, reader.tables.builds["component_Link"]


def test_pages_of_many_links_come_from_one_kept_table(
    cache: RecordCache, scanning: RecordCache, many_links: Path
) -> None:
    kept, builds = second_page(cache, many_links)
    scanned, unkept_builds = second_page(scanning, many_links)

    assert (kept.total, kept.names[0], kept.names[-1]) == (41_000, "l100", "l199")
    assert (builds, unkept_builds) == (1, 0)
    assert scanned == kept


@pytest.mark.parametrize(("length", "builds"), [(1, 1), (10_000, 0)])
def test_a_table_with_text_over_the_limit_is_not_kept(
    tmp_path: Path, length: int, builds: int
) -> None:
    n = mixed_network()
    n.c.generators.static["name_"] = "x" * length
    write_record_dir(exportable(n), tmp_path / "r")

    with RecordCache(table_bytes=10_000).open(tmp_path / "r") as reader:
        page = everything(reader, "Generator")
        assert reader.tables.builds["component_Generator"] == builds

    assert column(page, "name_") == ["x" * length] * 3
