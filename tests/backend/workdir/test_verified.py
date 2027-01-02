"""The private copies that untrusted files are read through."""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.charts.inputs.readers import read_vector
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir import verified
from pypsa_app.backend.workdir.record import load_source_network
from pypsa_app.backend.workdir.verified import hashed_copy, private_copy
from recordstats import set_record_pin_dir
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.mark.parametrize(
    ("read", "name"), [(load_source_network, "n.nc"), (read_vector, "v.geojson")]
)
def test_a_copy_that_cannot_be_written_is_transient(
    tmp_path: Path,
    read: Callable[[Path], object],
    name: str,
) -> None:
    path = tmp_path / name
    path.write_bytes(b"data")
    set_record_pin_dir(lambda: path)
    with pytest.raises(UnavailableError, match=name):
        read(path)


def test_a_kept_copy_is_reused_until_the_file_changes(tmp_path: Path) -> None:
    path = tmp_path / "cells.nc"
    path.write_bytes(b"one")
    with private_copy(path, "cells.nc", keep=True) as first:
        pass
    with private_copy(path, "cells.nc", keep=True) as second:
        assert second == first
    stat = path.stat()
    # A coarse kernel clock can give a quick rewrite the same ctime.
    while path.stat().st_ctime_ns == stat.st_ctime_ns:
        path.write_bytes(b"two")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with private_copy(path, "cells.nc", keep=True) as third:
        assert third.read_bytes() == b"two"


def test_a_read_does_not_wait_for_another_files_copy(tmp_path: Path) -> None:
    small, kept = tmp_path / "v.geojson", tmp_path / "cells.nc"
    for path in (small, kept):
        path.write_bytes(path.name.encode())
    with private_copy(kept, kept.name, keep=True):
        pass

    def read(path: Path, *, keep: bool) -> bytes:
        with private_copy(path, path.name, keep=keep) as copy:
            return copy.read_bytes()

    with ThreadPoolExecutor() as pool, verified._writing:
        assert pool.submit(read, small, keep=False).result(10) == b"v.geojson"
        assert pool.submit(read, kept, keep=True).result(10) == b"cells.nc"


def test_a_copy_is_on_the_records_filesystem(tmp_path: Path) -> None:
    set_record_pin_dir(lambda: tmp_path / "pins")
    path = tmp_path / "n.nc"
    path.write_bytes(b"data")
    with private_copy(path, "n.nc") as copy:
        assert copy.is_relative_to(tmp_path / "pins")


def test_a_store_file_is_copied_too(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path)})
    path = settings.store_path.resolve() / "tier" / "cells.nc"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"data")
    with private_copy(path, "cells.nc") as copy:
        assert copy != path
        assert copy.read_bytes() == b"data"


def test_kept_copies_are_bounded(tmp_path: Path) -> None:
    copies = []
    for index in range(4):
        path = tmp_path / f"{index}.nc"
        path.write_bytes(b"data")
        with private_copy(path, path.name, keep=True) as copy:
            copies.append(copy)
    assert [copy.exists() for copy in copies] == [False, False, True, True]


def test_a_copy_not_kept_is_removed(tmp_path: Path) -> None:
    path = tmp_path / "n.nc"
    path.write_bytes(b"data")
    with private_copy(path, "n.nc") as copy:
        assert copy.exists()
    assert not copy.exists()


def test_a_hashed_copy_has_the_digest_of_the_bytes_it_holds(tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_bytes(b"one")
    with hashed_copy(path, "x.csv") as (copy, digest):
        path.write_bytes(b"two")
        assert copy.read_bytes() == b"one"
        assert digest == hashlib.sha256(b"one").hexdigest()


def test_a_kept_copy_is_hashed_once(tmp_path: Path) -> None:
    path = tmp_path / "cells.nc"
    path.write_bytes(b"data")
    with hashed_copy(path, "cells.nc", keep=True) as (copy, first):
        pass
    copy.write_bytes(b"what a second hash would read")
    with hashed_copy(path, "cells.nc", keep=True) as (again, second):
        assert again == copy
    assert first == second == hashlib.sha256(b"data").hexdigest()


def test_a_private_file_is_not_copied_again(tmp_path: Path) -> None:
    path = tmp_path / "n.nc"
    path.write_bytes(b"data")
    with (
        private_copy(path, "n.nc") as copy,
        private_copy(copy, "n.nc", keep=True) as again,
    ):
        assert again == copy
    assert not copy.exists()
