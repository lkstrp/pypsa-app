"""Copying a guest-written folder through no link."""

from __future__ import annotations

import os
import shutil
import socket
import stat
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.workdir.copy import copy_tree
from runner.plugin.pypsa_app_snapshot import raw_link_target
from tests.support.fifo import call_without_blocking
from tests.support.folder_swap import swap_on_open
from tests.support.folder_tree import folder_tree
from tests.support.xattr import plant_guest_stat

if TYPE_CHECKING:
    from pathlib import Path


def _everything(_directory: str, _names: list[str]) -> list[str]:
    return []


@pytest.fixture
def src(tmp_path: Path) -> Path:
    folder = tmp_path / "src"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("a")
    (folder / "sub" / "b.txt").write_text("b")
    return folder


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "host" / "outside"
    folder.mkdir(parents=True)
    (folder / "secret").write_text("host secret")
    return folder


def test_files_and_folders_keep_mode_and_times(src: Path, tmp_path: Path) -> None:
    (src / "a.txt").chmod(0o750)
    os.utime(src / "a.txt", ns=(1_000_000_001, 2_000_000_002))
    (src / "sub").chmod(0o705)
    os.utime(src / "sub", ns=(3_000_000_003, 4_000_000_004))
    os.utime(src, ns=(5_000_000_005, 6_000_000_006))
    dst = tmp_path / "dst"

    copy_tree(src, dst, ignore=_everything, links="keep")

    assert folder_tree(dst) == {"a.txt": b"a", "sub": None, "sub/b.txt": b"b"}
    for name in ("a.txt", "sub", "."):
        before, after = (src / name).stat(), (dst / name).stat()
        assert (after.st_mode, after.st_mtime_ns) == (
            before.st_mode,
            before.st_mtime_ns,
        ), name


def test_a_pseudo_link_stays_one(src: Path, tmp_path: Path) -> None:
    pseudo = src / "sub" / "pseudo"
    pseudo.write_text("b.txt")
    plant_guest_stat(pseudo, uid=0, gid=0, mode=stat.S_IFLNK | 0o777)

    copy_tree(src, tmp_path / "dst", ignore=_everything, links="keep")

    assert raw_link_target(tmp_path / "dst" / "sub" / "pseudo") == "b.txt"


@pytest.mark.parametrize("links", ["keep", "drop"])
def test_a_link_is_recreated_or_left_out(
    src: Path, outside: Path, tmp_path: Path, links: str
) -> None:
    (src / "out").symlink_to(outside)
    (src / "dangling").symlink_to("nowhere")
    os.utime(src / "dangling", ns=(1, 2_000_000_002), follow_symlinks=False)
    dst = tmp_path / "dst"

    copy_tree(src, dst, ignore=_everything, links=links)

    kept = {p.name: str(p.readlink()) for p in dst.iterdir() if p.is_symlink()}
    if links == "drop":
        assert kept == {}
        return
    assert kept == {"out": str(outside), "dangling": "nowhere"}
    assert (dst / "dangling").lstat().st_mtime_ns == 2_000_000_002


def test_ignored_names_are_left_out_of_an_existing_destination(
    src: Path, tmp_path: Path
) -> None:
    dst = tmp_path / "dst"
    (dst / "sub").mkdir(parents=True)
    asked: list[str] = []

    def ignore(directory: str, names: list[str]) -> list[str]:
        asked.append(directory)
        return [n for n in names if n == "a.txt"]

    copy_tree(src, dst, ignore=ignore, links="keep")

    assert folder_tree(dst) == {"sub": None, "sub/b.txt": b"b"}
    assert sorted(asked) == [str(src), str(src / "sub")]


def test_fifos_and_sockets_are_left_out(
    src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(src / "fifo")
    with socket.socket(socket.AF_UNIX) as sock:
        # A relative name keeps the socket path within its length limit.
        monkeypatch.chdir(src)
        sock.bind("sock")
        call_without_blocking(
            src / "fifo",
            lambda: copy_tree(src, tmp_path / "dst", ignore=_everything, links="keep"),
        )

    assert sorted(p.name for p in (tmp_path / "dst").iterdir()) == ["a.txt", "sub"]


@pytest.mark.parametrize(
    ("swapped", "target"), [("a.txt", "secret"), ("sub", "")], ids=["file", "folder"]
)
def test_an_entry_swapped_for_a_link_brings_nothing_from_outside(
    src: Path,
    outside: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    swapped: str,
    target: str,
) -> None:
    swap_on_open(monkeypatch, src / swapped, outside / target)

    copy_tree(src, tmp_path / "dst", ignore=_everything, links="keep")

    assert (src / swapped).is_symlink()
    assert b"host secret" not in folder_tree(tmp_path / "dst").values()
    assert not (tmp_path / "dst" / swapped).exists()


def test_an_entry_that_vanished_is_skipped(
    src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.open

    def vanish_then_open(path: object, *args: object, **kwargs: object) -> int:
        if path == "sub" and (src / "sub").exists():
            shutil.rmtree(src / "sub")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", vanish_then_open)

    copy_tree(src, tmp_path / "dst", ignore=_everything, links="keep")

    assert folder_tree(tmp_path / "dst") == {"a.txt": b"a"}


@pytest.mark.parametrize("below", ["link", "link/deeper", "a.txt", "gone"])
def test_a_folder_below_that_is_reached_through_a_link_is_notfolder_tree(
    src: Path, outside: Path, tmp_path: Path, below: str
) -> None:
    (outside / "deeper").mkdir()
    (src / "link").symlink_to(outside)

    copy_tree(src, tmp_path / "dst", below=below, ignore=_everything, links="drop")

    assert not (tmp_path / "dst").exists()


def test_a_folder_below_isfolder_tree(src: Path, tmp_path: Path) -> None:
    copy_tree(src, tmp_path / "dst", below="sub", ignore=_everything, links="drop")

    assert folder_tree(tmp_path / "dst") == {"b.txt": b"b"}


def test_a_too_deeply_nested_folder_is_refused(src: Path, tmp_path: Path) -> None:
    (src / "/".join("d" * 100)).mkdir(parents=True)
    copy_tree(src, tmp_path / "dst", ignore=_everything, links="keep")
    (src / "/".join("d" * 101)).mkdir()

    with pytest.raises(UnprocessableError, match="100 levels"):
        copy_tree(src, tmp_path / "deeper", ignore=_everything, links="keep")
