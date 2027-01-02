from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
from base64 import urlsafe_b64encode
from dataclasses import asdict
from typing import TYPE_CHECKING

import pytest

from runner._folder import (
    Item,
    RemoteItem,
    Rules,
    Sent,
    _raw_text,
    apply_one,
    changed_by_run,
    decide,
    scan,
    to_delete,
    to_send,
)

if TYPE_CHECKING:
    from pathlib import Path

NO_RULES = Rules((), (), ())
MTIME = 1_700_000_000 * 10**9


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def file_item(path: str, text: str, mode: int = 0o644) -> Item:
    return Item(path, "file", digest(text), None, mode, MTIME, None)


def link_item(path: str, target: str) -> Item:
    return Item(path, "link", None, target, 0o777, MTIME, None)


def remote_item(path: str, **over: str) -> RemoteItem:
    fields = {"size": "1", "mtime": "1.0", "ctime": "1.0", "inode": "7"} | over
    return RemoteItem(path, "file", target=None, **fields)


def write(root: Path, path: str, text: str) -> Path:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    return file


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    return root


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    return write(tmp_path, "staging/a.txt", "run")


ITEMS = {
    "file": (lambda v: file_item("a", v)),
    "link": (lambda v: link_item("a", v)),
}


@pytest.mark.parametrize("kind", ITEMS)
@pytest.mark.parametrize(
    ("base", "local", "run", "expected"),
    [
        ("old", "old", "old", "same"),
        ("old", "mine", "old", "same"),
        ("old", None, "old", "same"),
        ("old", "old", "new", "write"),
        (None, None, "new", "write"),
        ("old", "new", "new", "write"),
        (None, "new", "new", "write"),
        ("old", "mine", "new", "keep_local"),
        ("old", None, "new", "keep_local"),
        (None, "mine", "new", "keep_local"),
    ],
)
def test_decide(kind, base, local, run, expected) -> None:
    item = ITEMS[kind]
    assert (
        decide(
            None if base is None else item(base),
            None if local is None else item(local),
            item(run),
        )
        == expected
    )


def test_decide_tells_a_file_from_a_link() -> None:
    base, run = file_item("a", "old"), file_item("a", "new")
    assert decide(base, link_item("a", "old"), run) == "keep_local"


def test_scan_lists_files_and_links(workdir: Path) -> None:
    write(workdir, "a.txt", "a")
    write(workdir, "runs/r/log", "log")
    write(workdir, "results/big.nc", "big")
    write(workdir, ".pixi/env", "env")
    (workdir / "in.lnk").symlink_to("a.txt")
    (workdir / "out.lnk").symlink_to("/etc/hosts")
    (workdir / "empty").mkdir()

    items, skipped, empty = scan(workdir, None, Rules(("results",), (), ()))

    assert set(items) == {"a.txt", "runs/r/log", "in.lnk"}
    assert skipped == {"out.lnk"}
    assert empty == {"empty"}
    assert items["a.txt"].digest == digest("a")
    assert items["a.txt"].source is None
    assert items["in.lnk"].kind == "link"
    assert items["in.lnk"].target == "a.txt"


def test_the_apps_own_folder_never_travels(workdir: Path) -> None:
    write(workdir, "a.txt", "a")
    write(workdir, ".pypsa-app/project.json", "id")
    paths = (".pypsa-app/project.json", ".Pypsa-App/project.json", ".pypsa-app")

    items, *_ = scan(workdir, None, NO_RULES)
    changed = changed_by_run(
        Sent(items, {}, NO_RULES), {p: remote_item(p) for p in paths}
    )

    assert set(items) == {"a.txt"}
    assert changed == {}


def store_object(tier: Path, text: str) -> Path:
    return write(tier, f"objects/{digest(text)[:2]}/{digest(text)}", text)


def test_scan_reads_a_store_link_as_its_file(workdir: Path, tmp_path: Path) -> None:
    blob = store_object(tmp_path / "tier", "blob")
    (workdir / "data").symlink_to(blob)

    items, *_ = scan(workdir, tmp_path / "tier", NO_RULES)

    assert items["data"].kind == "file"
    assert items["data"].digest == digest("blob")
    assert items["data"].source == str(blob)


def test_a_dangling_store_link_keeps_its_remote_copy(
    workdir: Path, tmp_path: Path
) -> None:
    missing = tmp_path / "tier" / "objects" / digest("x")[:2] / digest("x")
    (workdir / "data").symlink_to(missing)

    items, skipped, _ = scan(workdir, tmp_path / "tier", NO_RULES)

    remote = {"data": remote_item("data")}
    assert to_delete(items, skipped, remote, NO_RULES) == set()


def test_to_send_selects_everything_without_a_recorded_state() -> None:
    items = {"a": file_item("a", "a"), "l": link_item("l", "a")}
    assert to_send(items, {}, {}) == {"a", "l"}


def test_to_send_compares_content_and_the_remote_entry(workdir: Path) -> None:
    write(workdir, "same", "aaaa")
    changed = write(workdir, "changed", "aaaa")
    write(workdir, "touched", "aaaa")
    write(workdir, "gone", "aaaa")
    (workdir / "link").symlink_to("same")
    items, *_ = scan(workdir, None, NO_RULES)
    remote = {p: remote_item(p) for p in items}
    mirror = {p: (i.digest or i.target, i.mode, remote[p]) for p, i in items.items()}
    before = changed.stat()
    changed.write_text("bbbb")
    second = before.st_mtime_ns - before.st_mtime_ns % 10**9
    later = second + (before.st_mtime_ns + 1) % 10**9
    os.utime(changed, ns=(before.st_atime_ns, later))
    items, *_ = scan(workdir, None, NO_RULES)
    remote["touched"] = remote_item("touched", ctime="2.0")
    del remote["gone"]

    assert to_send(items, mirror, remote) == {"changed", "touched", "gone"}


def test_to_delete_selects_only_what_is_absent_locally() -> None:
    rules = Rules(("*.tmp",), ("/resources",), ("data/kept", "*.lic"))
    paths = [
        "stale",
        "old/stale",
        "here",
        "x.tmp",
        ".git/HEAD",
        ".snakemake/metadata/x",
        ".pypsa-app/runs/x",
        ".pypsa-app/x",
        "resources/net.nc",
        "data/kept/a",
        "gurobi.lic",
        "skipped",
        "skipped/below",
    ]
    remote = {p: remote_item(p) for p in paths}
    items = {"here": file_item("here", "h")}

    assert to_delete(items, {"skipped"}, remote, rules) == {"stale", "old/stale"}


def test_to_delete_keeps_the_markers_of_what_may_be_unfinished() -> None:
    def marker(output: str) -> str:
        return ".snakemake/incomplete/" + urlsafe_b64encode(output.encode()).decode()

    rules = Rules((), ("/resources",), ("kept",))
    items = {p: file_item(p, p) for p in ("a", "dir/b", "resources/c", "kept/d")}
    outputs = ("a", "dir", "resources/c", "kept", "not-here")
    remote = {p: remote_item(p) for p in [*items, *map(marker, outputs)]}
    remote[".snakemake/incomplete/migration_underway"] = remote_item("m")

    assert to_delete(items, set(), remote, rules) == {marker("a"), marker("dir")}
    hidden = Rules((".snakemake",), (), ())
    assert to_delete(items, set(), remote, hidden) == set()


def test_changed_by_run_compares_every_stat_field() -> None:
    rules = Rules(("*.tmp",), ("/resources",), ())
    before = {p: remote_item(p) for p in ("same", "size", "mtime", "ctime", "inode")}
    before["gone"] = remote_item("gone")
    sent = Sent({}, before, rules)
    after = {
        "same": remote_item("same"),
        "size": remote_item("size", size="2"),
        "mtime": remote_item("mtime", mtime="2.0"),
        "ctime": remote_item("ctime", ctime="2.0"),
        "inode": remote_item("inode", inode="8"),
        "new": remote_item("new"),
        "x.tmp": remote_item("x.tmp"),
        ".git/HEAD": remote_item(".git/HEAD"),
        "resources/net.nc": remote_item("resources/net.nc"),
    }

    assert set(changed_by_run(sent, after)) == {
        "size",
        "mtime",
        "ctime",
        "inode",
        "new",
    }


def test_sent_round_trips(tmp_path: Path) -> None:
    sent = Sent(
        {"a": file_item("a", "a"), "l": link_item("l", "a")},
        {"a": remote_item("a")},
        Rules(("x",), ("/y",), ("z",)),
    )
    assert Sent.from_dict(json.loads(json.dumps(asdict(sent)))) == sent


def test_apply_one_writes_a_new_file(workdir: Path, staged: Path) -> None:
    run = file_item("deep/er/a.txt", "run", mode=0o755)

    assert apply_one(workdir, staged, run, None) == "applied"

    landed = workdir / "deep/er/a.txt"
    assert landed.read_text() == "run"
    assert stat.S_IMODE(landed.stat().st_mode) == 0o755
    assert landed.stat().st_mtime_ns == MTIME
    assert [p.name for p in landed.parent.iterdir()] == ["a.txt"]


def test_a_path_the_store_cannot_hold_still_travels(
    workdir: Path, staged: Path
) -> None:
    # Over the store's limits on a path and on a link target.
    folder = "/".join(["d" * 200] * 6)
    write(workdir, f"{folder}/a.txt", "a")
    (workdir / "l").symlink_to(f"{folder}/a.txt")

    items, skipped, _ = scan(workdir, None, NO_RULES)

    assert set(items) == {f"{folder}/a.txt", "l"}
    assert skipped == set()
    run = file_item(f"{folder}/b.txt", "run")
    assert apply_one(workdir, staged, run, None) == "applied"


def test_apply_one_replaces_an_untouched_file(workdir: Path, staged: Path) -> None:
    write(workdir, "a.txt", "old")
    run, base = file_item("a.txt", "run"), file_item("a.txt", "old")

    assert apply_one(workdir, staged, run, base) == "applied"
    assert apply_one(workdir, staged, run, base) == "applied"

    assert (workdir / "a.txt").read_text() == "run"
    assert (workdir / "a.txt").stat().st_mtime_ns == MTIME
    assert [p.name for p in workdir.iterdir()] == ["a.txt"]


def test_apply_one_leaves_an_unchanged_file(workdir: Path, staged: Path) -> None:
    write(workdir, "a.txt", "mine")
    same = file_item("a.txt", "old")

    assert apply_one(workdir, staged, same, same) == "unchanged"
    assert (workdir / "a.txt").read_text() == "mine"


def test_apply_one_keeps_a_new_local_file(workdir: Path, staged: Path) -> None:
    write(workdir, "a.txt", "mine")

    assert apply_one(workdir, staged, file_item("a.txt", "run"), None) == "not_applied"
    assert (workdir / "a.txt").read_text() == "mine"


def test_apply_one_keeps_a_deletion(workdir: Path, staged: Path) -> None:
    run, base = file_item("sub/a.txt", "run"), file_item("sub/a.txt", "old")

    assert apply_one(workdir, staged, run, base) == "not_applied"
    assert not list(workdir.iterdir())


@pytest.mark.parametrize("before", ["old", None])
def test_an_edit_between_check_and_write_survives(
    workdir: Path, staged: Path, monkeypatch: pytest.MonkeyPatch, before
) -> None:
    if before is not None:
        write(workdir, "a.txt", before)
    base = None if before is None else file_item("a.txt", before)
    real = os.fchmod

    # The last step before the write.
    def edit_then_chmod(fd, mode):
        write(workdir, "a.txt", "edited")
        real(fd, mode)

    monkeypatch.setattr(os, "fchmod", edit_then_chmod)

    assert apply_one(workdir, staged, file_item("a.txt", "run"), base) == "not_applied"
    assert (workdir / "a.txt").read_text() == "edited"
    assert [p.name for p in workdir.iterdir()] == ["a.txt"]


@pytest.mark.parametrize("before", ["old", None])
def test_apply_one_works_without_hard_links(
    workdir: Path, staged: Path, monkeypatch: pytest.MonkeyPatch, before
) -> None:
    def refuse(*_args, **_kwargs):
        raise OSError(errno.ENOTSUP, "no hard links")

    monkeypatch.setattr(os, "link", refuse)
    if before is not None:
        write(workdir, "a.txt", before)
    base = None if before is None else file_item("a.txt", before)

    assert apply_one(workdir, staged, file_item("a.txt", "run"), base) == "applied"
    assert (workdir / "a.txt").read_text() == "run"
    assert (workdir / "a.txt").stat().st_mtime_ns == MTIME
    assert [p.name for p in workdir.iterdir()] == ["a.txt"]


@pytest.mark.parametrize("before", ["old", None])
def test_a_copy_cut_short_leaves_the_path_and_the_staged_file_as_they_were(
    workdir: Path, staged: Path, monkeypatch: pytest.MonkeyPatch, before
) -> None:
    def refuse(*_args, **_kwargs):
        raise OSError(errno.ENOTSUP, "no hard links")

    seen = []

    # What a kill in the middle of the copy would leave.
    def look(_read, written):
        written.write(b"r")
        written.flush()
        path = workdir / "a.txt"
        seen.append(path.read_text() if path.exists() else None)
        seen.append(staged.stat().st_mtime_ns)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", refuse)
    monkeypatch.setattr(shutil, "copyfileobj", look)
    if before is not None:
        write(workdir, "a.txt", before)
    base = None if before is None else file_item("a.txt", before)
    unwritten = staged.stat().st_mtime_ns

    with pytest.raises(KeyboardInterrupt):
        apply_one(workdir, staged, file_item("a.txt", "run"), base)

    assert seen == [before, unwritten]


@pytest.mark.parametrize("parent", ["link", "file"])
def test_apply_one_does_not_pass_a_replaced_parent(
    workdir: Path, staged: Path, tmp_path: Path, parent
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    if parent == "link":
        (workdir / "sub").symlink_to(outside)
    else:
        write(workdir, "sub", "mine")

    run = file_item("sub/a.txt", "run")
    assert apply_one(workdir, staged, run, None) == "not_applied"
    assert not list(outside.iterdir())


def test_apply_one_keeps_a_local_folder(workdir: Path, staged: Path) -> None:
    (workdir / "a.txt").mkdir()

    assert apply_one(workdir, staged, file_item("a.txt", "run"), None) == "not_applied"


def test_apply_one_never_creates_the_project(tmp_path: Path, staged: Path) -> None:
    with pytest.raises(FileNotFoundError):
        apply_one(tmp_path / "gone", staged, file_item("a.txt", "run"), None)
    assert not (tmp_path / "gone").exists()


def test_apply_one_replaces_an_untouched_store_link(
    workdir: Path, staged: Path, tmp_path: Path
) -> None:
    blob = store_object(tmp_path / "tier", "old")
    (workdir / "a.txt").symlink_to(blob)
    base = scan(workdir, tmp_path / "tier", NO_RULES)[0]["a.txt"]

    assert apply_one(workdir, staged, file_item("a.txt", "run"), base) == "applied"
    assert not (workdir / "a.txt").is_symlink()
    assert (workdir / "a.txt").read_text() == "run"
    assert blob.read_text() == "old"


@pytest.mark.parametrize("before", ["old", None])
def test_apply_one_writes_a_link(workdir: Path, before) -> None:
    if before is not None:
        (workdir / "l").symlink_to(before)
    base = None if before is None else link_item("l", before)

    assert apply_one(workdir, None, link_item("l", "new"), base) == "applied"
    assert str((workdir / "l").readlink()) == "new"
    assert [p.name for p in workdir.iterdir()] == ["l"]


def test_apply_one_keeps_a_link_the_user_changed(workdir: Path) -> None:
    (workdir / "l").symlink_to("mine")
    run, base = link_item("l", "new"), link_item("l", "old")

    assert apply_one(workdir, None, run, base) == "not_applied"
    assert str((workdir / "l").readlink()) == "mine"


def test_apply_one_refuses_a_link_out_of_the_project(workdir: Path) -> None:
    assert apply_one(workdir, None, link_item("l", "/etc"), None) == "not_applied"
    assert not list(workdir.iterdir())


@pytest.mark.parametrize("to", ["file", "store_link"])
@pytest.mark.parametrize("form", ["plain", "dot", "absolute", "climbing"])
def test_apply_one_replaces_an_untouched_link_however_written(
    workdir: Path, tmp_path: Path, form: str, to: str
) -> None:
    if to == "store_link":
        (workdir / "a.txt").symlink_to(store_object(tmp_path / "tier", "a"))
    else:
        write(workdir, "a.txt", "a")
    write(workdir, "b.txt", "b")
    (workdir / "sub").mkdir()
    raw = {
        "plain": "a.txt",
        "dot": "./a.txt",
        "absolute": str(workdir / "a.txt"),
        "climbing": "sub/../a.txt",
    }[form]
    (workdir / "l").symlink_to(raw)
    items, *_ = scan(workdir, tmp_path / "tier", NO_RULES)
    saved = json.dumps(asdict(Sent(items, {}, NO_RULES)))
    base = Sent.from_dict(json.loads(saved)).items["l"]
    run = link_item("l", "b.txt")

    assert apply_one(workdir, None, run, base) == "applied"
    assert apply_one(workdir, None, run, base) == "applied"
    assert str((workdir / "l").readlink()) == "b.txt"


def test_apply_one_raises_on_a_missing_staged_file(workdir: Path, staged: Path) -> None:
    staged.unlink()

    with pytest.raises(FileNotFoundError):
        apply_one(workdir, staged, file_item("sub/a.txt", "run"), None)
    assert not (workdir / "sub").exists()


@pytest.mark.parametrize("in_the_way", ["file", "loop"])
def test_raw_text_of_a_link_whose_folder_was_replaced(
    workdir: Path, in_the_way: str
) -> None:
    """`scan` reads the text after the walk, so the folder may be gone by then."""
    if in_the_way == "file":
        write(workdir, "d", "now a file")
    else:
        (workdir / "d").symlink_to("d")

    assert _raw_text(workdir / "d" / "l", 0) is None
