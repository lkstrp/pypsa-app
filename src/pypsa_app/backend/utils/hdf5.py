"""The process-wide HDF5 lock, and the check that a file holds all its own data."""

import threading
from pathlib import Path

import h5py
from h5py import h5d, h5l, h5o, h5t  # ty: ignore[missing-module-member]

from pypsa_app.backend.errors import UnprocessableError

__all__ = ["HDF5_LOCK", "require_self_contained"]

HDF5_LOCK = threading.RLock()
"""Reentrant lock around every HDF5 read, as the library is not thread-safe."""

_CLASSIC_NETCDF = b"CDF"


def _dataset_reason(dataset: h5d.DatasetID) -> str | None:
    plist = dataset.get_create_plist()
    if plist.get_layout() == h5d.VIRTUAL:
        return "keeps data in another file (a virtual dataset)"
    if plist.get_external_count() > 0:
        return "keeps data in another file (external storage)"
    # PyTables reads the target, which may be a dataset no link leads to.
    if dataset.get_type().detect_class(h5t.REFERENCE):
        return "stores object references"
    return None


def _refusal_reason(f: h5py.File) -> str | None:
    """Return why `f` may hold data outside its own links, `None` if it cannot."""

    def visit(name: bytes, info: h5l.LinkInfo) -> str | None:
        if info.type == h5l.TYPE_SOFT:
            # A target inside the file is reached through its hard links.
            return None
        if info.type != h5l.TYPE_HARD:
            return "keeps data in another file (an external link)"
        obj = h5o.open(f.id, name)
        return _dataset_reason(obj) if isinstance(obj, h5d.DatasetID) else None

    return f.id.links.visit(visit, info=True)


def require_self_contained(path: Path, name: str) -> None:
    """Refuse the NetCDF or HDF5 file at `path` unless all its data is inside it.

    HDF5 opens the files a dataset or link names, with any path on the host.
    `name` is what the refusal calls the file.
    """
    with HDF5_LOCK:
        try:
            if h5py.is_hdf5(path):
                with h5py.File(path, "r") as f:
                    reason = _refusal_reason(f)
            else:
                with path.open("rb") as raw:
                    if raw.read(len(_CLASSIC_NETCDF)) != _CLASSIC_NETCDF:
                        msg = "neither HDF5 nor classic NetCDF"
                        raise ValueError(msg)  # noqa: TRY301  # reworded below
                reason = None
        except Exception as exc:
            kind = "HDF5" if path.suffix.lower() == ".h5" else "NetCDF"
            msg = f"{name} could not be read as a {kind} file"
            raise UnprocessableError(msg) from exc
    if reason is not None:
        msg = f"{name} {reason}, which is not allowed"
        raise UnprocessableError(msg)
