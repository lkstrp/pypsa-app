"""`require_self_contained` finds a reference wherever a file hides it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import h5py
import pytest
import tables

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.utils.hdf5 import require_self_contained
from tests.support.linked_files import add_reference, write_marker

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return write_marker(tmp_path / "outside")


def test_link_below_a_group_cycle_is_refused(tmp_path: Path, marker: Path) -> None:
    path = tmp_path / "cycle.h5"
    with h5py.File(path, "w") as f:
        inner = f.create_group("a/b")
        inner["back"] = f["a"]
        add_reference(inner.create_group("c"), "link", marker)
    with pytest.raises(UnprocessableError, match="an external link"):
        require_self_contained(path, "cycle.h5")


def test_link_behind_a_user_block_is_refused(tmp_path: Path, marker: Path) -> None:
    path = tmp_path / "block.nc"
    with h5py.File(path, "w", userblock_size=512) as f:
        add_reference(f, "link", marker)
    # Behind a classic NetCDF signature, so the prefix alone cannot decide.
    with path.open("r+b") as raw:
        raw.write(b"CDF\x01")
    with pytest.raises(UnprocessableError, match="an external link"):
        require_self_contained(path, "block.nc")


def test_object_references_are_refused(tmp_path: Path) -> None:
    """PyTables reads the target of one, which need not be linked in the file."""
    path = tmp_path / "refs.h5"
    with h5py.File(path, "w") as f:
        f["target"] = [1, 2]
        refs = f.create_dataset("refs", shape=(1,), dtype=h5py.ref_dtype)
        refs[0] = f["target"].ref
    with tables.open_file(str(path)) as store:
        assert store.root.refs.read()[0][0].tolist() == [1, 2]
    with pytest.raises(UnprocessableError, match="object references"):
        require_self_contained(path, "refs.h5")


def test_soft_links_and_cycles_are_accepted(tmp_path: Path) -> None:
    path = tmp_path / "plain.h5"
    with h5py.File(path, "w") as f:
        f["a/values"] = [1, 2, 3]
        f["a/self"] = f["a"]
        f["alias"] = h5py.SoftLink("/a/values")
    require_self_contained(path, "plain.h5")


@pytest.mark.parametrize("content", [b"", b"not a data file", b"\x89HDF\r\n\x1a\nxx"])
def test_unreadable_file_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "broken.nc"
    path.write_bytes(content)
    with pytest.raises(UnprocessableError, match=r"broken\.nc could not be read"):
        require_self_contained(path, "broken.nc")
