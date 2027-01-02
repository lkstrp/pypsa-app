"""The private copies that untrusted files are read through."""

from __future__ import annotations

import errno
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.services.charts.inputs.readers import read_vector
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir import tree, verified
from pypsa_app.backend.workdir.record import load_source_network
from pypsa_app.backend.workdir.verified import (
    FileChangedError,
    open_verified,
    private_copy,
)
from recordstats import set_record_pin_dir
from runner.plugin.pypsa_app_snapshot import NOT_THERE, open_regular, open_resolved
from tests.support.fifo import call_without_blocking
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable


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


def _socket(path: Path) -> None:
    # Bound by name, since a socket address is limited to about 100 bytes.
    here = Path.cwd()
    os.chdir(path.parent)
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(path.name)
    finally:
        os.chdir(here)


def _linked_leaf(path: Path) -> None:
    (path.parent / "real").write_bytes(b"data")
    path.symlink_to(path.parent / "real")


def _linked_parent(path: Path) -> None:
    real = path.parent.parent / "real"
    real.mkdir()
    (real / path.name).write_bytes(b"data")
    path.parent.rmdir()
    path.parent.symlink_to(real)


_NO_REGULAR_FILE = [_linked_leaf, _linked_parent, os.mkfifo, _socket, Path.mkdir]


def _refusal(path: Path, open_it: Callable[[], object]) -> OSError:
    """What `open_it` raises, failing rather than hanging when it blocks on `path`."""
    with pytest.raises(OSError) as refused:  # noqa: PT011 the caller checks the errno
        call_without_blocking(path, open_it)
    return refused.value


@pytest.mark.parametrize("make", _NO_REGULAR_FILE)
def test_what_is_no_regular_file_is_refused(
    tmp_path: Path, make: Callable[[Path], object]
) -> None:
    path = tmp_path / "d" / "f"
    path.parent.mkdir()
    make(path)

    assert _refusal(path, lambda: open_resolved(path)).errno in NOT_THERE
    assert isinstance(_refusal(path, lambda: open_verified(path)), FileChangedError)


@pytest.mark.parametrize("make", [os.mkfifo, _socket, Path.mkdir])
def test_open_regular_refuses_what_is_no_regular_file(
    tmp_path: Path, make: Callable[[Path], object]
) -> None:
    path = tmp_path / "f"
    make(path)

    def read() -> None:
        with open_regular(path):
            pass

    assert _refusal(path, read).errno in NOT_THERE


@pytest.mark.parametrize("name", ["gone", "gone/f"])
def test_a_missing_file_is_not_found(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    refused = _refusal(path, lambda: open_verified(path))

    assert isinstance(refused, FileNotFoundError)
    assert refused.errno == errno.ENOENT


@pytest.mark.skipif(
    not (hasattr(os, "O_PATH") or hasattr(os, "O_SEARCH")),
    reason="walking an unreadable folder needs O_PATH or O_SEARCH",
)
def test_a_folder_that_is_searchable_but_not_readable_is_walked(
    tmp_path: Path,
) -> None:
    path = tmp_path / "d" / "f"
    path.parent.mkdir()
    path.write_bytes(b"data")
    path.parent.chmod(0o111)
    try:
        with open_verified(path) as handle:
            assert handle.read() == b"data"
    finally:
        path.parent.chmod(0o755)


def test_a_link_into_the_store_still_opens(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path / "data")})
    blob = settings.store_path.resolve() / "shared.csv"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"data")
    root = tmp_path / "project"
    root.mkdir()
    (root / "f.csv").symlink_to(blob)
    project = SimpleNamespace(path=str(root))

    with tree.open_workdir_file(project, "f.csv") as handle:
        assert handle.read() == b"data"


def test_a_parent_swapped_out_of_the_project_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, outside = tmp_path / "project", tmp_path / "outside"
    for folder in (root / "d", outside):
        folder.mkdir(parents=True)
        (folder / "f").write_bytes(b"data")
    real = Path.resolve

    def resolve_then_swap(self: Path, *args: Any, **kwargs: Any) -> Path:
        resolved = real(self, *args, **kwargs)
        # Resolving the root is the last step of the containment check.
        if self == root and not (root / "d").is_symlink():
            (root / "d").rename(tmp_path / "aside")
            (root / "d").symlink_to(outside)
        return resolved

    monkeypatch.setattr(Path, "resolve", resolve_then_swap)

    with pytest.raises(NotFoundError):
        tree.resolve_visible(SimpleNamespace(path=str(root)), "d/f", must_exist=True)
