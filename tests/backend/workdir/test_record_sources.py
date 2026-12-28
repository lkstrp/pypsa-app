"""Network files are read only when all their data is inside the file itself."""

from __future__ import annotations

import shutil
from pathlib import Path

import h5py
import netCDF4
import openpyxl
import pypsa
import pytest
import tables

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.workdir.record import is_network_source, load_source_network
from tests.support.linked_files import (
    REFERENCES,
    add_reference,
    write_linked_file,
    write_marker,
)

EUR_MINI = Path(__file__).parents[2] / "fixtures" / "networks" / "eur_mini.nc"


@pytest.fixture(params=[".nc", ".h5"])
def network_file(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """A plain PyPSA export in each HDF5-based format."""
    path = tmp_path / f"network{request.param}"
    if request.param == ".nc":
        shutil.copy(EUR_MINI, path)
    else:
        n = pypsa.Network()
        n.add("Bus", "only")
        n.export_to_hdf5(path)
    return path


def _link(path: Path, kind: str, tmp_path: Path) -> None:
    marker = write_marker(tmp_path / "outside")
    with h5py.File(path, "r+") as f:
        add_reference(f, kind, marker)


@pytest.mark.parametrize("kind", REFERENCES)
def test_network_with_data_in_another_file_is_refused(
    network_file: Path, tmp_path: Path, kind: str
) -> None:
    _link(network_file, kind, tmp_path)
    with pytest.raises(UnprocessableError, match=REFERENCES[kind]) as refusal:
        load_source_network(network_file, display_name="mine")
    assert str(refusal.value).startswith("mine ")
    assert str(tmp_path) not in str(refusal.value)


def test_uppercase_suffix_is_checked_too(tmp_path: Path) -> None:
    path = tmp_path / "NETWORK.NC"
    shutil.copy(EUR_MINI, path)
    _link(path, "storage", tmp_path)
    with pytest.raises(UnprocessableError, match="external storage"):
        load_source_network(path)


def test_network_swapped_after_the_check_is_not_read(
    network_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pypsa.Network

    def swap_then_open(source: str) -> pypsa.Network:
        network_file.write_bytes(b"swapped")
        return real(source)

    monkeypatch.setattr(pypsa, "Network", swap_then_open)
    assert len(load_source_network(network_file).buses) > 0


def test_a_link_is_not_followed(network_file: Path, tmp_path: Path) -> None:
    link = tmp_path / f"link{network_file.suffix}"
    link.symlink_to(network_file)
    with pytest.raises(UnprocessableError, match="could not be read"):
        load_source_network(link)


@pytest.mark.parametrize("kind", REFERENCES)
def test_refused_network_is_recognised_without_opening_its_data(
    network_file: Path, tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _link(network_file, kind, tmp_path)

    def opened(*_: object, **__: object) -> None:
        pytest.fail("a refused file was opened")

    monkeypatch.setattr(netCDF4, "Dataset", opened)
    monkeypatch.setattr(tables, "open_file", opened)
    # So its conversion runs and names why the file is refused.
    assert is_network_source(network_file) is True


@pytest.mark.parametrize("suffix", [".nc", ".h5"])
def test_refused_file_that_is_no_network_is_no_source(
    tmp_path: Path, suffix: str
) -> None:
    marker = write_marker(tmp_path / "outside")
    path = write_linked_file(tmp_path / f"cells{suffix}", "link", marker)
    assert is_network_source(path) is False


def test_plain_network_still_opens(network_file: Path) -> None:
    assert is_network_source(network_file) is True
    assert len(load_source_network(network_file).buses) > 0


def test_a_file_without_a_suffix_is_read_by_its_name(
    network_file: Path, tmp_path: Path
) -> None:
    # A content store file is named by its hash alone.
    blob = shutil.copy(network_file, tmp_path / "blob")
    name = f"results/{network_file.name}"
    assert is_network_source(blob, name) is True
    assert len(load_source_network(blob, display_name=name).buses) > 0


def test_a_workbook_without_a_suffix_is_sniffed_by_its_name(tmp_path: Path) -> None:
    book = openpyxl.Workbook()
    book.active.title = "network"
    book.save(tmp_path / "blob")
    assert is_network_source(tmp_path / "blob", "network.xlsx") is True
