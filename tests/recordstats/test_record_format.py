"""The record layout, read back through `open_record`.

Each test writes a network to a record and reads it through the stable SQL views,
the contract every consumer relies on.
"""

from __future__ import annotations

import errno
import fcntl
import gc
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pypsa
import pytest
from datarecord.tools.pypsa import PyPSA

from recordstats import pin, set_record_link_roots, set_record_pin_dir
from recordstats.cache import open_record
from recordstats.errors import (
    CorruptRecordError,
    RecordReadError,
    RecordUnavailableError,
)
from recordstats.record import (
    close_datarecord,
    corrupt,
    load_network,
    open_datarecord,
    port_columns,
    record_name,
)
from recordstats.views import LONG_COLUMNS
from tests.recordstats.networks import (
    dispatch_network,
    solved,
    write_record_dir,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

EUR_MINI = Path(__file__).parents[1] / "fixtures" / "networks" / "eur_mini.nc"


# The module's shared records live in one worker.
pytestmark = pytest.mark.xdist_group("recordstats-format")


def _record(n: pypsa.Network, tmp_path: Path) -> Path:
    path = tmp_path / "record"
    write_record_dir(n, path)
    return path


@pytest.fixture(scope="module")
def sited(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The record of `_sited`, only read."""
    return _record(_sited(), tmp_path_factory.mktemp("sited"))


@pytest.fixture(scope="module")
def dispatched(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[pypsa.Network, Path]:
    """The solved dispatch network and its record, only read."""
    n = solved(dispatch_network())
    return n, _record(n, tmp_path_factory.mktemp("dispatched"))


def _wide(frame: pd.DataFrame, n: pypsa.Network) -> pd.DataFrame:
    """A long view as `snapshot x name`, in the network's own snapshot order."""
    wide = frame.pivot_table(
        index="snapshot", columns="name", values="value", aggfunc="first"
    )
    return wide.reindex(n.snapshots)


def _sited() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "H2", "wind", "gas"])
    n.add("Bus", ["a", "b"], carrier="AC")
    n.add("Bus", "h", carrier="H2")
    n.add("Generator", "wind1", bus="a", carrier="wind", p_nom=10.0, efficiency=0.4)
    n.add("Generator", "plain", bus="a", p_nom=3.0)
    n.add(
        "Link",
        "l3",
        bus0="a",
        bus1="b",
        bus2="h",
        p_nom=5.0,
        efficiency=0.9,
        efficiency2=0.3,
    )
    return n


def test_the_static_view_carries_the_carrier_and_refilled_defaults(
    sited: Path,
) -> None:
    with open_record(sited) as reader:
        frame = reader.query(f"SELECT * FROM {reader.static_view('Generator')}")
        columns = reader.static_columns("Generator")

    by_name = frame.set_index("name")
    assert by_name.loc["wind1", "carrier"] == "wind"
    # No carrier row falls back to the registry default.
    assert by_name.loc["plain", "carrier"] == ""
    # The writer drops default cells; the view refills them, typed.
    assert by_name.loc["plain", "capital_cost"] == 0.0
    assert not bool(by_name.loc["plain", "p_nom_extendable"])
    assert bool(by_name.loc["plain", "active"])
    assert np.isinf(by_name.loc["plain", "p_nom_max"])
    assert columns["p_nom"] == "DOUBLE"
    assert columns["p_nom_extendable"] == "BOOLEAN"
    assert columns["carrier"] == "VARCHAR"


def test_a_carrier_less_type_has_no_carrier_column(sited: Path) -> None:
    with open_record(sited) as reader:
        assert "carrier" not in reader.static_columns("Carrier")
        assert "carrier" in reader.static_columns("Bus")


def test_the_connection_view_gives_roles_in_port_order(sited: Path) -> None:
    with open_record(sited) as reader:
        link = reader.query(
            f"SELECT * FROM {reader.connections_view('Link')} ORDER BY order_key"
        )
        generator = reader.query(
            f"SELECT * FROM {reader.connections_view('Generator')} WHERE name = 'plain'"
        )

    assert list(zip(link["bus"], link["role"], link["order_key"], strict=True)) == [
        ("a", "input", 0),
        ("b", "output", 1),
        ("h", "output", 2),
    ]
    assert list(generator["role"]) == ["attached"]
    assert list(generator["order_key"]) == [0]


def test_the_output_views_match_the_solved_network(
    dispatched: tuple[pypsa.Network, Path],
) -> None:
    n, path = dispatched
    with open_record(path) as reader:
        p0 = reader.query(f"SELECT * FROM {reader.output_view('p0')}")
        p = reader.query(f"SELECT * FROM {reader.output_view('p')}")

    assert list(p0.columns) == list(LONG_COLUMNS)
    wide = _wide(p0, n)
    np.testing.assert_allclose(
        wide[list(n.links_t.p0.columns)].to_numpy(),
        n.links_t.p0.to_numpy(),
        atol=1e-6,
    )
    by_name = p.pivot_table(
        index="snapshot", columns="name", values="value", aggfunc="first"
    ).reindex(n.snapshots)
    # `p` holds the one-port types' flows; a bus balance is no record attribute.
    for name in n.generators_t.p.columns:
        np.testing.assert_allclose(by_name[name], n.generators_t.p[name], atol=1e-6)
    assert not set(n.buses_t.p.columns) & set(by_name.columns) - set(
        n.loads_t.p.columns
    )


def test_input_efficiency_holds_link_port_one_and_generator_rows(
    sited: Path,
) -> None:
    with open_record(sited) as reader:
        rows = reader.query(f"SELECT * FROM {reader.attribute_view('efficiency')}")
        second = reader.query(f"SELECT * FROM {reader.attribute_view('efficiency2')}")
        specs = reader.attribute_specs("Link")

    by_name = rows.set_index("name")
    assert by_name.loc["l3", "bus"] == "b"
    assert by_name.loc["l3", "value"] == pytest.approx(0.9)
    assert by_name.loc["wind1", "bus"] == "a"
    assert by_name.loc["wind1", "value"] == pytest.approx(0.4)
    assert set(second["name"]) == {"l3"}
    assert second["bus"].iloc[0] == "h"
    assert second["value"].iloc[0] == pytest.approx(0.3)
    assert specs["efficiency2"]["connection"] is True
    assert specs["efficiency2"]["time_varying"] is True
    assert specs["efficiency2"]["dtype"] == "DOUBLE"


def test_attribute_specs_advertise_only_what_a_view_serves(sited: Path) -> None:
    with open_record(sited) as reader:
        specs = reader.attribute_specs("Link")
        columns = reader.static_columns("Link")

    # Topology is the connection view's, never a static attribute.
    assert not {"bus0", "bus1", "bus2"} & set(specs)
    # Every static spec is a column of the static view.
    for name, spec in specs.items():
        assert spec["time_varying"] or name in columns, name


def test_absent_facts_are_empty_typed_views(sited: Path) -> None:
    with open_record(sited) as reader:
        empty = reader.query(f"SELECT * FROM {reader.output_view('p_nom_opt')}")
        unknown = reader.query(f"SELECT * FROM {reader.attribute_view('nonesuch')}")

    for frame in (empty, unknown):
        assert frame.empty
        assert list(frame.columns) == list(LONG_COLUMNS)


def test_eur_mini_imports_with_the_names_pypsa_gives_on_load(tmp_path: Path) -> None:
    n = pypsa.Network(str(EUR_MINI))
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        for c in n.components:
            if c.static.empty or c.name not in reader.components:
                continue
            names = reader.query(f"SELECT name FROM {reader.static_view(c.name)}")
            assert sorted(names["name"]) == sorted(c.static.index), c.name

    assert list(load_network(path).buses.index) == list(n.buses.index)


@pytest.mark.parametrize(
    ("manifest", "problem"),
    [
        ('{"schema": ', "its manifest could not be read"),
        ('{"schema": {"meta": {}}}', "its manifest has no attributes"),
    ],
    ids=["garbled", "without-attributes"],
)
def test_a_malformed_manifest_is_corrupt(
    tmp_path: Path, manifest: str, problem: str
) -> None:
    (tmp_path / "manifest.json").write_text(manifest)

    with pytest.raises(CorruptRecordError, match=problem):
        open_datarecord(tmp_path)


def _edit_manifest(path: Path, edit: Callable[[dict[str, Any]], None]) -> None:
    manifest = path / "manifest.json"
    body = json.loads(manifest.read_text())
    edit(body)
    manifest.write_text(json.dumps(body))


@pytest.fixture
def link_root(tmp_path: Path) -> Iterator[Path]:
    """A directory a record may link into, for the one test."""
    root = tmp_path / "store"
    root.mkdir()
    set_record_link_roots(lambda: root)
    yield root
    set_record_link_roots()


def _move_and_link(entry: Path, root: Path) -> Path:
    """Move `entry` of a record into `root` and leave a link to it."""
    target = root / f"blob-{entry.name}"
    entry.rename(target)
    entry.symlink_to(target)
    return target


@pytest.mark.parametrize("name", ["attributes/p_nom.parquet", "attributes"])
@pytest.mark.usefixtures("link_root")
def test_a_link_out_of_the_record_is_corrupt(tmp_path: Path, name: str) -> None:
    path = _record(_sited(), tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _move_and_link(path / name, outside)

    with pytest.raises(CorruptRecordError, match="link") as refusal:
        open_datarecord(path)
    assert str(tmp_path) not in str(refusal.value)


@pytest.mark.parametrize("name", ["x[1].record", "x*.record", "x?.record"])
def test_a_record_path_with_a_glob_reads_its_own_files(
    tmp_path: Path, name: str
) -> None:
    write_record_dir(dispatch_network(), tmp_path / "x1.record")
    path = _record(_sited(), tmp_path).rename(tmp_path / name)

    assert load_network(path).links.p_nom.to_dict() == {"l3": 5.0}


def test_a_file_swapped_after_the_open_is_not_read(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    data = path / "attributes" / "p_nom.parquet"
    record = open_datarecord(path)
    outside = tmp_path / "outside.parquet"
    pq.write_table(pa.table({"marker": ["TOPSECRT"]}), outside)
    data.unlink()
    data.symlink_to(outside)
    try:
        assert PyPSA.build(record).links.p_nom.to_dict() == {"l3": 5.0}
    finally:
        close_datarecord(record)


def test_a_record_swapped_for_a_link_is_corrupt(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    path.symlink_to(path.rename(tmp_path / "other"))

    with pytest.raises(CorruptRecordError):
        open_datarecord(path)


def test_a_manifest_rewritten_after_the_open_is_not_read(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    others = set(pin.private_dir().glob("*/manifest.json"))
    record = open_datarecord(path)
    (view,) = set(pin.private_dir().glob("*/manifest.json")) - others
    before = view.read_text()
    (path / "manifest.json").write_text("{}")

    assert view.read_text() == before
    close_datarecord(record)
    assert not view.parent.exists()


def test_only_the_files_of_the_record_are_pinned(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    for name in ("junk.bin", "attributes/manifest.json"):
        (path / name).write_bytes(b"junk")
    view = pin.pin_record(path).path

    assert (view / "manifest.json").is_file()
    assert (view / "attributes" / "p_nom.parquet").is_file()
    assert not (view / "junk.bin").exists()
    assert not (view / "attributes" / "manifest.json").exists()
    shutil.rmtree(view)


def test_directories_below_the_first_level_are_not_pinned(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    (path / "attributes" / "deep" / "deeper").mkdir(parents=True)
    view = pin.pin_record(path).path

    assert (view / "attributes" / "p_nom.parquet").is_file()
    assert not (view / "attributes" / "deep").exists()
    shutil.rmtree(view)


def test_a_view_that_cannot_be_written_is_transient(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _record(_sited(), tmp_path)

    def full(*_: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfileobj", full)
    with pytest.raises(RecordUnavailableError):
        open_datarecord(path)


def test_the_views_of_a_dead_process_are_removed(tmp_path: Path) -> None:
    dead, alive = tmp_path / "dead", tmp_path / "alive"
    for home in (dead, alive):
        home.mkdir()
        (home / ".lock").touch()
    with (alive / ".lock").open() as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        pin._sweep(tmp_path)

    assert not dead.exists()
    assert alive.exists()


def test_a_linked_manifest_is_corrupt(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _move_and_link(path / "manifest.json", outside)

    with pytest.raises(CorruptRecordError, match="link"):
        open_datarecord(path)


def test_a_link_into_a_link_root_is_read(tmp_path: Path, link_root: Path) -> None:
    n = _sited()
    path = _record(n, tmp_path)
    _move_and_link(path / "attributes" / "p_nom.parquet", link_root)

    assert load_network(path).links.p_nom.to_dict() == {"l3": 5.0}


@pytest.mark.parametrize("name", ["attributes/p_nom.parquet", "attributes"])
def test_a_link_root_on_another_filesystem_is_not_copied(
    tmp_path: Path, link_root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    path = _record(_sited(), tmp_path)
    blob = _move_and_link(path / name, link_root)
    data = blob / "p_nom.parquet" if blob.is_dir() else blob
    real, views = os.link, pin.private_dir()

    def link(src: str, dst: Path, **kwargs: Any) -> None:
        if dst.is_relative_to(views):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(src, dst, **kwargs)

    monkeypatch.setattr(os, "link", link)
    record = open_datarecord(path)
    try:
        assert data.stat().st_nlink == 2
        assert PyPSA.build(record).links.p_nom.to_dict() == {"l3": 5.0}
    finally:
        close_datarecord(record)
    assert data.stat().st_nlink == 1


def test_a_dangling_link_into_a_link_root_still_opens(
    tmp_path: Path, link_root: Path
) -> None:
    path = _record(_sited(), tmp_path)
    _move_and_link(path / "attributes" / "p_nom.parquet", link_root).unlink()

    close_datarecord(open_datarecord(path))


def test_a_linked_directory_in_a_link_root_is_read(
    tmp_path: Path, link_root: Path
) -> None:
    path = _record(_sited(), tmp_path)
    attributes = _move_and_link(path / "attributes", link_root)
    # Links inside it are pinned as well, and one to a directory is not followed.
    _move_and_link(attributes / "p_nom.parquet", link_root)
    (attributes / "loop").symlink_to(attributes)

    assert load_network(path).links.p_nom.to_dict() == {"l3": 5.0}


@pytest.mark.parametrize("name", ["attributes/p_nom.parquet", "attributes"])
def test_a_store_entry_swapped_after_the_open_is_not_read(
    tmp_path: Path, link_root: Path, name: str
) -> None:
    path = _record(_sited(), tmp_path)
    blob = _move_and_link(path / name, link_root)
    record = open_datarecord(path)
    outside = tmp_path / "outside"
    blob.rename(outside)
    data = outside / "p_nom.parquet" if outside.is_dir() else outside
    table = pq.read_table(data)
    value = table.schema.get_field_index("value")
    swapped = pa.array([99.0] * len(table), table.schema.field(value).type)
    data.unlink()
    pq.write_table(table.set_column(value, "value", swapped), data)
    blob.symlink_to(outside)
    try:
        assert PyPSA.build(record).links.p_nom.to_dict() == {"l3": 5.0}
    finally:
        close_datarecord(record)


def test_a_store_entry_swapped_for_a_link_during_the_open_is_corrupt(
    tmp_path: Path, link_root: Path
) -> None:
    path = _record(_sited(), tmp_path)
    blob = _move_and_link(path / "attributes" / "p_nom.parquet", link_root)

    # The root is asked for between resolving the link and opening its target.
    def swap() -> Path:
        blob.symlink_to(blob.rename(tmp_path / "outside.parquet"))
        return link_root

    set_record_link_roots(swap)
    with pytest.raises(CorruptRecordError, match="special file"):
        open_datarecord(path)


@pytest.mark.parametrize("kind", ["dimensions", "attributes"])
@pytest.mark.parametrize("name", ["../../evil", "/etc/evil", "*", 1])
def test_a_manifest_naming_a_file_by_path_is_corrupt(
    tmp_path: Path, kind: str, name: object
) -> None:
    path = _record(_sited(), tmp_path)
    _edit_manifest(path, lambda body: body["files"][kind].append(name))

    with pytest.raises(CorruptRecordError, match="file name"):
        open_datarecord(path)


def test_an_open_record_cannot_reach_the_network(tmp_path: Path) -> None:
    record = open_datarecord(_record(_sited(), tmp_path))
    con = record.workspace.con
    try:
        with pytest.raises(duckdb.Error, match=r"httpfs|disabled"):
            con.execute("SELECT * FROM read_csv('https://127.0.0.1:9/x.csv')")
        with pytest.raises(duckdb.Error, match="locked"):
            con.execute("SET disabled_filesystems=''")
        with pytest.raises(duckdb.Error, match="locked"):
            con.execute("SET autoload_known_extensions=true")
    finally:
        close_datarecord(record)


def _setting(con: duckdb.DuckDBPyConnection, name: str) -> Any:
    row = con.execute("SELECT current_setting($name)", {"name": name}).fetchone()
    assert row is not None
    return row[0]


def test_an_open_record_is_limited_in_memory_and_threads(sited: Path) -> None:
    chosen = _setting(duckdb.connect(), "threads")
    record = open_datarecord(sited)
    con = record.workspace.con
    try:
        # 3 GB, which DuckDB reports in binary units.
        assert _setting(con, "memory_limit") == "2.7 GiB"
        assert _setting(con, "threads") == min(8, chosen)
        for statement in (
            "SET memory_limit='100GB'",
            "SET threads=64",
            "SET temp_directory='elsewhere'",
        ):
            with pytest.raises(duckdb.Error, match="locked"):
                con.execute(statement)
    finally:
        close_datarecord(record)


def test_closing_a_record_removes_its_view_and_spill_directory(
    sited: Path, tmp_path: Path
) -> None:
    # A quote in the path must not end the SQL literal.
    set_record_pin_dir(lambda: tmp_path / "it's")
    try:
        record = open_datarecord(sited)
    finally:
        set_record_pin_dir(None)
    spill = Path(_setting(record.workspace.con, "temp_directory"))
    view = spill.with_suffix("")
    assert spill.name == f"{view.name}.spill"
    assert view.is_relative_to((tmp_path / "it's").resolve())
    assert (view / "manifest.json").is_file()
    spill.mkdir(exist_ok=True)
    (spill / "block").touch()

    close_datarecord(record)

    assert not view.exists()
    assert not spill.exists()


def test_running_out_of_memory_is_not_a_malformed_record() -> None:
    with (
        pytest.raises(RecordReadError, match="more memory than the app gives") as info,
        corrupt("its entities"),
    ):
        raise duckdb.OutOfMemoryException("could not allocate block")

    assert not isinstance(info.value, CorruptRecordError)


def test_running_out_of_memory_while_loading_is_not_a_malformed_record(
    sited: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def build(*_args: object) -> None:
        raise duckdb.OutOfMemoryException("could not allocate block")

    monkeypatch.setattr(PyPSA, "build", build)

    with pytest.raises(RecordReadError, match="more memory than the app gives") as info:
        load_network(sited)

    assert not isinstance(info.value, CorruptRecordError)


def test_the_record_outlives_its_workspace_handle(sited: Path) -> None:
    record = open_datarecord(sited)
    gc.collect()

    assert record.dimensions["snapshot"].count("*").fetchall() == [(3,)]
    close_datarecord(record)


def _components() -> pypsa.Network:
    n = pypsa.Network()
    n.add("Bus", ["a", "b", "c"])
    n.add("Generator", "g", bus="a")
    n.add("Line", "ln", bus0="a", bus1="b")
    n.add("Link", "lk", bus0="a", bus1="b", bus2="c")
    return n


def test_port_columns_of_a_one_port_type() -> None:
    c = _components().components["Generator"]

    assert port_columns(c) == {
        "bus": ("bus", 0),
        "p": ("p", 0),
        "q": ("q", 0),
        "efficiency": ("efficiency", 0),
    }


def test_port_columns_of_a_branch() -> None:
    c = _components().components["Line"]

    assert port_columns(c) == {
        "bus0": ("bus", 0),
        "bus1": ("bus", 1),
        "p0": ("p", 0),
        "p1": ("p", 1),
        "q0": ("q", 0),
        "q1": ("q", 1),
    }


def test_port_columns_of_a_three_port_link() -> None:
    columns = port_columns(_components().components["Link"])

    assert columns["bus0"] == ("bus", 0)
    assert columns["bus2"] == ("bus", 2)
    assert columns["p0"] == ("p", 0)
    assert columns["p2"] == ("p", 2)
    assert columns["efficiency"] == ("efficiency", 1)
    assert columns["efficiency2"] == ("efficiency", 2)
    assert "efficiency0" not in columns


def test_record_name_splits_the_port_off_a_column() -> None:
    assert record_name("Link", "efficiency2") == ("efficiency", 2)
    assert record_name("Link", "efficiency") == ("efficiency", 1)
    assert record_name("Link", "p_nom") == ("p_nom", None)
    assert record_name("Generator", "p") == ("p", 0)
    assert record_name("Line", "bus1") == ("bus", 1)


def test_a_record_round_trips_through_load_network(
    dispatched: tuple[pypsa.Network, Path],
) -> None:
    n, path = dispatched
    built = load_network(path)

    assert list(built.buses.index) == list(n.buses.index)
    assert built.objective == pytest.approx(n.objective)
    pd.testing.assert_frame_equal(
        built.generators_t.p, n.generators_t.p, check_freq=False, atol=1e-6
    )


def _three_port_link() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "H2", "gas"])
    n.add("Bus", ["a", "b"], carrier="AC")
    n.add("Bus", "h", carrier="H2")
    n.add("Generator", "g", bus="a", p_nom=20.0, marginal_cost=1.0)
    n.add("Load", "d", bus="b", p_set=[1.0, 2.0, 3.0])
    n.add("Load", "dh", bus="h", p_set=[1.0 / 3, 2.0 / 3, 1.0])
    n.add(
        "Link",
        "l3",
        bus0="a",
        bus1="b",
        bus2="h",
        p_nom=20.0,
        efficiency=0.9,
        efficiency2=0.3,
    )
    return solved(n)


def test_a_link_output_p_is_its_internal_flow_not_its_port_rows(
    tmp_path: Path,
) -> None:
    n = _three_port_link()
    with open_record(_record(n, tmp_path)) as reader:
        rows = reader.query(f"SELECT * FROM {reader.output_view('p')}")

    link = rows[rows["name"] == "l3"]
    assert len(link) == len(n.snapshots)
    expected = n.c["Link"].dynamic["p"]["l3"]
    np.testing.assert_allclose(
        _wide(link, n)["l3"].to_numpy(), expected.to_numpy(), atol=1e-6
    )
    assert "bus" not in link.columns or link["bus"].isna().all()


def test_a_link_flow_maps_to_the_internal_name() -> None:
    assert record_name("Link", "p") == ("p_internal", None)


def test_the_static_columns_of_a_type_do_not_depend_on_the_hash_seed(
    sited: Path,
) -> None:
    code = (
        "import sys;from pathlib import Path;"
        "from recordstats.cache import open_record;"
        "r=open_record(Path(sys.argv[1]));"
        "print([list(r.static_columns(c)) for c in ('Bus', 'Generator')])"
    )
    children = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(sited)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            stdout=subprocess.PIPE,
            text=True,
        )
        for seed in ("1", "2", "3")
    ]
    outputs = [child.communicate()[0] for child in children]

    assert [child.returncode for child in children] == [0, 0, 0]
    assert len(set(outputs)) == 1


def test_descriptions_pass_through_the_reader(sited: Path) -> None:
    registry = pypsa.components.types.get("Generator")
    with open_record(sited) as reader:
        spec = reader.attribute_specs("Generator")["p_nom"]
        component = reader.component_description("Generator")
        missing = reader.component_description("NoSuchType")
        bus = reader.resolve_attribute("Bus", "v_nom")

    assert spec["description"] == registry.defaults.loc["p_nom", "description"]
    assert component
    assert component == registry.description
    assert missing is None
    assert bus.description


def _duplicate_first_row(parquet: Path) -> None:
    table = pq.read_table(parquet)
    pq.write_table(pa.concat_tables([table, table.slice(0, 1)]), parquet)


def test_a_duplicate_static_row_is_refused_naming_the_table(
    sited: Path, tmp_path: Path
) -> None:
    path = shutil.copytree(sited, tmp_path / "record")
    _duplicate_first_row(path / "attributes" / "p_nom.parquet")

    with (
        open_record(path) as reader,
        pytest.raises(CorruptRecordError, match="p_nom"),
    ):
        reader.query(f"SELECT * FROM {reader.static_view('Generator')}")


def test_a_duplicate_snapshot_weighting_row_is_refused(
    sited: Path, tmp_path: Path
) -> None:
    path = shutil.copytree(sited, tmp_path / "record")
    _duplicate_first_row(path / "attributes" / "snapshot_weighting_generators.parquet")

    with (
        open_record(path) as reader,
        pytest.raises(CorruptRecordError, match="snapshot_weighting_generators"),
    ):
        reader.query(f"SELECT * FROM {reader.snapshot_weightings}")
