"""The conversion stamp's name and currency, written at conversion and read back."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.networks.scan import _is_stale_record, display_name
from pypsa_app.backend.workdir.networks import ScannedRecord, ScannedSource
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    ConversionStamp,
    convert_to_record,
    is_record_dir,
    read_stamp,
    record_version,
    write_network_record,
)
from recordstats import open_record


def _network(name: str) -> pypsa.Network:
    # Records need timestamp snapshots.
    n = pypsa.Network(name=name)
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b")
    return n


@pytest.fixture(scope="module")
def eur_record(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One conversion for the whole module, `record` hands out copies."""
    return _convert(tmp_path_factory.mktemp("eur"), "net", "net.nc", "EUR")


@pytest.fixture
def record(eur_record: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(eur_record, tmp_path / "net.record"))


def _convert(tmp_path: Path, name: str, file: str, currency: str | None) -> Path:
    source = tmp_path / file
    _network(name).export_to_netcdf(source)
    dest = source.with_suffix(".record")
    convert_to_record(
        source,
        dest,
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path=None,
        run_id=None,
        display_name=file,
        replace=True,
        currency=currency,
    )
    return dest


def test_a_manifest_stamped_before_currency_existed_reads_none(record: Path) -> None:
    manifest = record / "manifest.json"
    data = json.loads(manifest.read_text())
    del data["meta"]["pypsa_app"]["currency"]
    manifest.write_text(json.dumps(data))
    stamp = read_stamp(record)
    assert stamp is not None
    assert stamp.currency is None


def test_an_unnamed_network_is_stamped_with_its_file_stem(tmp_path: Path) -> None:
    stamp = read_stamp(_convert(tmp_path, "", "solved_2030.nc", None))
    assert stamp is not None
    assert (stamp.name, stamp.currency) == ("solved_2030", None)


def test_a_record_stamped_with_the_pypsa_default_name_lists_its_stem() -> None:
    stamp = ConversionStamp(
        format=RECORD_FORMAT, name="Unnamed Network", origin="converted"
    )
    assert display_name(stamp, "results/networks/solved_2030.record") == "solved_2030"


def test_a_long_network_name_is_stamped_at_255_characters(tmp_path: Path) -> None:
    stamp = read_stamp(_convert(tmp_path, "n" * 300, "net.nc", None))
    assert stamp is not None
    assert stamp.name == "n" * 254 + "…"


def test_a_record_stamped_with_a_long_name_lists_at_255_characters() -> None:
    stamp = ConversionStamp(format=RECORD_FORMAT, name="n" * 300, origin="converted")
    assert display_name(stamp, "results/net.record") == "n" * 254 + "…"


def test_the_stamp_lands_in_the_manifest_meta_beside_the_a3_schema(
    record: Path,
) -> None:
    stamp = read_stamp(record)
    assert stamp is not None
    assert (stamp.name, stamp.currency) == ("net", "EUR")
    manifest = json.loads((record / "manifest.json").read_text())
    assert manifest["meta"]["pypsa_app"] == stamp.model_dump()
    assert manifest["meta"]["pypsa_app"]["format"] == RECORD_FORMAT == 3
    assert manifest["schema"]["meta"]["format"] == "pypsa-parquet"
    assert is_record_dir(record)


@pytest.mark.parametrize(
    "manifest",
    [{"meta": {"pypsa": {}, "pypsa_app": {"format": 1}}}, {"schema": {"meta": {}}}],
    ids=["an-old-layout", "another-tools-record"],
)
def test_a_dir_without_a_pypsa_schema_is_no_record_dir(
    tmp_path: Path, manifest: dict[str, object]
) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    assert not is_record_dir(tmp_path)


@pytest.mark.parametrize(
    "stamp_json", [{"format": "bad"}, {"unexpected": True}, ["not", "a", "stamp"]]
)
def test_a_stamp_failing_validation_reads_as_a_bare_converted_stamp(
    record: Path, stamp_json: object
) -> None:
    manifest = json.loads((record / "manifest.json").read_text())
    manifest["meta"]["pypsa_app"] = stamp_json
    (record / "manifest.json").write_text(json.dumps(manifest))
    stamp = read_stamp(record)
    assert stamp is not None
    assert (stamp.format, stamp.name, stamp.origin) == (0, "", "converted")


@pytest.mark.parametrize("snapshots", [None, range(3)])
def test_write_refuses_non_timestamp_snapshots(
    tmp_path: Path, snapshots: range | None
) -> None:
    n = pypsa.Network()
    n.add("Bus", "b")
    if snapshots is not None:
        n.set_snapshots(snapshots)
    with pytest.raises(UnprocessableError, match="timestamp snapshots"):
        write_network_record(n, tmp_path / "out.record")
    assert not (tmp_path / "out.record").exists()


def test_write_joins_the_words_of_a_custom_column_name(tmp_path: Path) -> None:
    # PyPSA-Eur's sector networks carry `energy to power ratio` on their links.
    n = _network("net")
    n.add("Bus", "c")
    n.add("Link", "l", bus0="b", bus1="c")
    n.links["energy to power ratio"] = 6.0
    n.links["tag"] = "kept"
    write_network_record(n, tmp_path / "out.record")
    with open_record(tmp_path / "out.record") as reader:
        names = [c for c in reader.static_columns("Link") if "energy" in c]
        frame = reader.static("Link", ["energy_to_power_ratio", "tag"])
    assert names == ["energy_to_power_ratio"]
    assert frame.to_dict("records") == [
        {"name": "l", "energy_to_power_ratio": 6.0, "tag": "kept"}
    ]


def test_write_leaves_a_custom_column_whose_joined_name_is_taken(
    tmp_path: Path,
) -> None:
    n = _network("net")
    n.add("Bus", "c")
    n.add("Link", "l", bus0="b", bus1="c")
    n.links["a b"] = 1.0
    n.links["a_b"] = 2.0
    with pytest.raises(UnprocessableError, match="is not a name"):
        write_network_record(n, tmp_path / "out.record")


def test_write_leaves_a_custom_column_whose_joined_name_is_an_attribute(
    tmp_path: Path,
) -> None:
    # A bus has `p` as a series only, so no static column shows the name is held.
    n = _network("net")
    n.buses["p "] = 7.0
    assert "p" not in n.buses.columns
    with pytest.raises(UnprocessableError, match="is not a name"):
        write_network_record(n, tmp_path / "out.record")
    assert "p " in n.buses.columns


def test_a_record_stamped_with_format_2_reads_as_stale() -> None:
    source = ScannedSource(path="net.nc", size=10, mtime_ns=20, record="net.record")
    stamp = ConversionStamp(
        format=2,
        name="net",
        origin="converted",
        source_path="net.nc",
        source_size=10,
        source_mtime_ns=20,
    )
    record = ScannedRecord(path="net.record", stamp=stamp, version="")
    assert _is_stale_record(source, record)
    current = stamp.model_copy(update={"format": RECORD_FORMAT})
    assert not _is_stale_record(source, ScannedRecord("net.record", current, ""))


@pytest.mark.parametrize(
    ("stamped", "found", "mtime_ns", "stale"),
    [
        ("a" * 64, "a" * 64, 99, False),
        ("a" * 64, "b" * 64, 20, True),
        (None, "a" * 64, 99, True),
        (None, "a" * 64, 20, False),
        ("a" * 64, None, 99, True),
        ("a" * 64, None, 20, False),
    ],
    ids=[
        "same-hash-other-mtime",
        "other-hash-same-mtime",
        "unstamped-other-mtime",
        "unstamped-same-mtime",
        "plain-file-other-mtime",
        "plain-file-same-mtime",
    ],
)
def test_the_source_hash_decides_over_the_mtime_when_both_sides_have_one(
    stamped: str | None, found: str | None, mtime_ns: int, *, stale: bool
) -> None:
    source = ScannedSource("net.nc", 10, mtime_ns, "net.record", digest=found)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name="net",
        origin="converted",
        source_path="net.nc",
        source_size=10,
        source_mtime_ns=20,
        source_sha256=stamped,
    )
    record = ScannedRecord("net.record", stamp, "")
    assert _is_stale_record(source, record) is stale


def test_linked_manifests_placed_at_different_times_have_different_versions(
    record: Path, tmp_path: Path
) -> None:
    # Every store file has the one mtime, so the link's own tells records apart.
    blob = shutil.copy(record / "manifest.json", tmp_path / "blob")
    versions = []
    for name, placed in [("one", 1_000_000), ("two", 2_000_000)]:
        linked = tmp_path / f"{name}.record"
        linked.mkdir()
        (linked / "manifest.json").symlink_to(blob)
        os.utime(linked / "manifest.json", (placed, placed), follow_symlinks=False)
        versions.append(record_version(linked))
    assert versions[0] != versions[1]
