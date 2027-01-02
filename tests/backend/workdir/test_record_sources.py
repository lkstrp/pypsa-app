"""Network files are read only when all their data is inside the file itself."""

from __future__ import annotations

import contextlib
import os
import pickle
import shutil
from pathlib import Path

import h5py
import netCDF4
import numpy as np
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.workdir.record import (
    load_source_network,
)
from pypsa_app.backend.workdir.source_header import (
    is_network_source,
)
from tests.support.linked_files import (
    REFERENCES,
    add_reference,
    write_linked_file,
    write_marker,
)

EUR_MINI = Path(__file__).parents[2] / "fixtures" / "networks" / "eur_mini.nc"


@pytest.fixture
def network_file(tmp_path: Path) -> Path:
    """A plain PyPSA export."""
    path = tmp_path / "network.nc"
    shutil.copy(EUR_MINI, path)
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
    real = pypsa.Network.import_from_netcdf

    def swap_then_open(n: pypsa.Network, source: Path) -> None:
        network_file.write_bytes(b"swapped")
        real(n, source)

    monkeypatch.setattr(pypsa.Network, "import_from_netcdf", swap_then_open)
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
    # So its conversion runs and names why the file is refused.
    assert is_network_source(network_file) is True


def test_refused_file_that_is_no_network_is_no_source(tmp_path: Path) -> None:
    marker = write_marker(tmp_path / "outside")
    path = write_linked_file(tmp_path / "cells.nc", "link", marker)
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


@pytest.mark.parametrize("suffix", [".h5", ".xlsx", ".H5"])
def test_another_format_is_no_source_and_is_not_opened(
    tmp_path: Path, suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / f"network{suffix}"
    with h5py.File(path, "w") as f:
        f.create_group("network")

    def opened(*_: object, **__: object) -> None:
        pytest.fail("a file of another format was opened")

    monkeypatch.setattr(h5py, "is_hdf5", opened)
    monkeypatch.setattr(h5py, "File", opened)
    monkeypatch.setattr(netCDF4, "Dataset", opened)
    assert is_network_source(path) is False


def test_the_loader_refuses_another_format_before_it_reads(tmp_path: Path) -> None:
    # The file is not there, so reading it first would say so instead.
    with pytest.raises(UnprocessableError) as refusal:
        load_source_network(tmp_path / "blob", display_name="results/grid.h5")
    assert str(refusal.value) == (
        "HDF5 networks are not read, only .nc networks are accepted. Convert it "
        'with: pypsa.Network("grid.h5").export_to_netcdf("grid.nc")'
    )


class _StoredObject:
    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self) -> tuple:
        return (os.mkdir, (str(self.marker),))


def test_a_stored_object_under_an_nc_name_does_not_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    path = tmp_path / "network.nc"
    with h5py.File(path, "w") as f:
        # PyTables unpickles such an attribute of the `network` group.
        f.create_group("network").attrs["payload"] = np.bytes_(
            pickle.dumps(_StoredObject(marker), protocol=0)
        )
    with contextlib.suppress(UnprocessableError):
        load_source_network(path)
    assert not marker.exists()
