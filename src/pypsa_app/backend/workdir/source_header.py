"""Whether a file is a network, read from its header without loading PyPSA."""

from __future__ import annotations

import logging
from pathlib import Path

import h5py
import netCDF4

from pypsa_app.backend.utils.hdf5 import HDF5_LOCK
from pypsa_app.backend.workdir.manifest import SUPPORTED_SOURCE_SUFFIXES

logger = logging.getLogger(__name__)


def _has_network_attribute(path: Path) -> bool:
    with HDF5_LOCK:
        if h5py.is_hdf5(path):
            with h5py.File(path, "r") as f:
                return any(name.startswith("network_") for name in f.attrs)
        with netCDF4.Dataset(path) as ds:
            return any(name.startswith("network_") for name in ds.ncattrs())


def is_network_source(path: Path, name: str = "") -> bool:
    """Return whether `path` looks like a PyPSA network, from its header alone.

    Never raises, and opens no other file that `path` names. A network that does name
    one is still a source, as its conversion then says why it is refused. `name` gives
    the suffix of a content store file, which has none.
    """
    suffix = (path.suffix or Path(name).suffix).lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        return False
    try:
        return _has_network_attribute(path)
    except Exception:
        logger.debug("header of %s is not readable", path.name, exc_info=True)
        return False
