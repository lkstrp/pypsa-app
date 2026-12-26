"""Crafted HDF5 files whose data sits in another file on the host."""

from __future__ import annotations

from typing import TYPE_CHECKING

import h5py

if TYPE_CHECKING:
    from pathlib import Path

MARKER = b"TOPSECRT"

REFERENCES = {
    "storage": "external storage",
    "virtual": "a virtual dataset",
    "link": "an external link",
}
"""Each reference kind, with the reason its refusal names."""


def write_marker(root: Path) -> Path:
    """Return a file holding `MARKER`, outside any project, to be pointed at.

    It is an HDF5 file with `MARKER` as its dataset `v`, stored at `marker_offset`.
    """
    root.mkdir(parents=True, exist_ok=True)
    marker = root / "marker.h5"
    with h5py.File(marker, "w") as f:
        f.create_dataset("v", data=list(MARKER), dtype="i1")
    return marker


def marker_offset(marker: Path) -> int:
    return marker.read_bytes().index(MARKER)


def add_reference(group: h5py.Group, kind: str, marker: Path) -> None:
    """Add a dataset `leak` to `group`, whose values are those of `marker`."""
    shape = (len(MARKER),)
    if kind == "storage":
        source = (str(marker), marker_offset(marker), len(MARKER))
        group.create_dataset("leak", shape=shape, dtype="i1", external=[source])
    elif kind == "virtual":
        layout = h5py.VirtualLayout(shape=shape, dtype="i1")
        layout[:] = h5py.VirtualSource(str(marker), "v", shape=shape)
        group.create_virtual_dataset("leak", layout)
    else:
        group["leak"] = h5py.ExternalLink(str(marker), "v")


def write_linked_file(path: Path, kind: str, marker: Path) -> Path:
    """Write an HDF5 file at `path` holding only the reference `kind`."""
    with h5py.File(path, "w") as f:
        add_reference(f, kind, marker)
    return path
