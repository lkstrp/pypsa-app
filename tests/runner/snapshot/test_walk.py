"""The workdir walk: what it lists, and when it rehashes."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import stat
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.schemas.store import LinkTarget, PathText
from pypsa_app.backend.services.store.snapshots import _check_path
from pypsa_app.backend.workdir.paths import run_config_path, run_record_path
from runner.plugin.pypsa_app_snapshot._rules import (
    MAX_LINK_CHARS,
    MAX_PATH_CHARS,
    path_problem,
)
from runner.plugin.pypsa_app_snapshot._walk import (
    hash_open,
    load_other,
    load_state,
    tier_object,
    walk,
    walk_live,
)
from tests.support.file_names import skip_if_name_refused
from tests.support.folder_swap import swap_while_hashing
from tests.support.xattr import plant_guest_stat

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.plugin.pypsa_app_snapshot import WalkResult

walk_mod = importlib.import_module("runner.plugin.pypsa_app_snapshot._walk")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes, mtime_s: int = 1_600_000_000) -> Path:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(mtime_s * 10**9, mtime_s * 10**9))
    return path


def by_path(rows: list) -> dict[str, str]:
    return {r.path: r.hash for r in rows}


def test_walk_sees_a_changed_an_added_and_a_deleted_file(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "keep.txt", b"keep")
    put(work, "edit.txt", b"one")
    put(work, "gone.txt", b"bye")
    assert by_path(walk(work, tier).files) == {
        "keep.txt": sha(b"keep"),
        "edit.txt": sha(b"one"),
        "gone.txt": sha(b"bye"),
    }

    put(work, "edit.txt", b"two!", mtime_s=1_600_000_100)
    put(work, "sub/new.txt", b"new")
    (work / "gone.txt").unlink()
    rows = walk(work, tier).files
    assert by_path(rows) == {
        "keep.txt": sha(b"keep"),
        "edit.txt": sha(b"two!"),
        "sub/new.txt": sha(b"new"),
    }
    edit = next(r for r in rows if r.path == "edit.txt")
    assert (edit.size, edit.mtime_ns) == (4, 1_600_000_100 * 10**9)


def test_walk_takes_entry_types_from_the_scan_not_extra_lstats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "small.txt", b"small")
    put(work, "sub/also.txt", b"also")

    def _no_lstat(self: Path) -> os.stat_result:
        raise AssertionError(f"lstat of {self}")

    monkeypatch.setattr(type(work), "lstat", _no_lstat)

    assert by_path(walk(work, tier).files) == {
        "small.txt": sha(b"small"),
        "sub/also.txt": sha(b"also"),
    }


def test_unchanged_entries_are_not_rehashed(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    path = put(work, "a.txt", b"aaaa")
    walk(work, tier)

    hashed: list[str] = []

    def counting(file: BinaryIO, rel: str) -> str:
        hashed.append(rel)
        return hash_open(file)

    walk(work, tier, hasher=counting)
    assert hashed == []

    # Same size and mtime, different bytes: the cache is trusted, not the content.
    ino = path.stat().st_ino
    path.write_bytes(b"bbbb")
    os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)
    assert path.stat().st_ino == ino
    assert by_path(walk(work, tier, hasher=counting).files) == {"a.txt": sha(b"aaaa")}
    assert hashed == []


def test_walk_rehashes_a_file_touched_within_the_racy_window(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    path = put(work, "fresh.txt", b"aaaa")
    walk(work, tier)
    st = path.stat()
    # The previous walk ran in the same tick the file was last written.
    state_file = work / ".pypsa-app/state/walk.json"
    state = json.loads(state_file.read_text())
    state["written_ns"] = st.st_mtime_ns
    state_file.write_text(json.dumps(state))

    path.write_bytes(b"bbbb")
    os.utime(path, ns=(st.st_mtime_ns, st.st_mtime_ns))
    assert by_path(walk(work, tier).files) == {"fresh.txt": sha(b"bbbb")}


_FORGED: list[object] = [
    "../../x",
    "evil.example#",
    "/etc/x",
    "",
    "A" * 64,
    "a" * 63,
    None,
    7,
]


def _forge(state_file: Path, rel: str, digest: object) -> None:
    state = json.loads(state_file.read_text())
    state["entries"][rel][3] = digest
    state_file.write_text(json.dumps(state))


@pytest.mark.parametrize("digest", _FORGED, ids=repr)
def test_a_forged_walk_state_digest_costs_one_rehash(
    tmp_path: Path, digest: object
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"aaaa")
    put(work, "b.txt", b"bbbb")
    walk(work, tier)
    _forge(work / ".pypsa-app/state/walk.json", "a.txt", digest)
    assert set(load_state(work)[1]) == {"b.txt"}

    hashed: list[str] = []

    def counting(file: BinaryIO, rel: str) -> str:
        hashed.append(rel)
        return hash_open(file)

    rows = walk(work, tier, hasher=counting).files
    assert by_path(rows) == {"a.txt": sha(b"aaaa"), "b.txt": sha(b"bbbb")}
    assert hashed == ["a.txt"]


@pytest.mark.parametrize(
    "entry", [None, "abcd", {}, [], [1, 2, 3]], ids=["null", "str", "dict", "0", "3"]
)
def test_a_misshapen_walk_state_entry_is_dropped(tmp_path: Path, entry: object) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"aaaa")
    walk(work, tier)
    state_file = work / ".pypsa-app/state/walk.json"
    state = json.loads(state_file.read_text())
    state["entries"]["a.txt"] = entry
    state_file.write_text(json.dumps(state))
    assert by_path(walk(work, tier).files) == {"a.txt": sha(b"aaaa")}


@pytest.mark.parametrize("digest", [d for d in _FORGED if isinstance(d, str)], ids=repr)
def test_the_tier_path_refuses_a_malformed_digest(tmp_path: Path, digest: str) -> None:
    with pytest.raises(ValueError, match="digest"):
        tier_object(tmp_path, digest)


def test_a_link_to_a_tier_file_not_named_by_a_digest_leaves_the_project(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    target = put(tier, "objects/ev/evil.example#", b"x")
    work.mkdir()
    (work / "l").symlink_to(target)
    result = walk(work, tier)
    assert result.files == []
    assert [(s.path, s.reason) for s in result.skipped] == [("l", "outside_root")]


def test_walk_never_lists_excludes(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    for rel in (
        ".git/HEAD",
        ".pixi/envs/x",
        ".pypsa-app/state/walk.json",
        ".snakemake/conda/x",
        ".snakemake/storage/y/z",
        ".snakemake/singularity/s",
        ".pypsa-app/runs/x/store-token",
    ):
        put(work, rel, b"x")
    put(work, ".snakemake/metadata/m", b"m")
    put(work, ".pypsa-app/notes.md", b"n")
    put(work, "results/a.csv", b"a")
    assert sorted(by_path(walk(work, tier).files)) == [
        ".pypsa-app/notes.md",
        ".snakemake/metadata/m",
        "results/a.csv",
    ]


def test_walk_takes_tier_links_from_the_target_and_skips_other_links(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    digest = sha(b"payload")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"payload")
    link = work / "results" / "out.nc"
    link.parent.mkdir()
    link.symlink_to(blob)
    os.utime(link, ns=(1_500_000_000 * 10**9,) * 2, follow_symlinks=False)
    put(work, "real.txt", b"r")
    (work / "other").symlink_to(work / "real.txt")

    rows = {r.path: r for r in walk(work, tier).files}
    assert sorted(rows) == ["real.txt", "results/out.nc"]
    out = rows["results/out.nc"]
    assert (out.hash, out.size, out.mtime_ns) == (
        digest,
        7,
        1_500_000_000 * 10**9,
    )
    assert out.source == blob


def test_a_link_whose_blob_was_evicted_keeps_its_row(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    digest = sha(b"payload")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"payload")
    link = work / "out.nc"
    link.symlink_to(blob)
    os.utime(link, ns=(1_500_000_000 * 10**9,) * 2, follow_symlinks=False)
    state = work / ".pypsa-app/state/walk.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        json.dumps(
            {
                "written_ns": 1,
                "entries": {"out.nc": [0, 7, 1_500_000_000 * 10**9, digest, 0o664]},
            }
        )
    )

    blob.unlink()
    rows = walk(work, tier).files
    assert [(r.path, r.hash, r.size, r.mode) for r in rows] == [
        ("out.nc", digest, 7, 0o664)
    ]


def test_walk_takes_a_guest_pseudo_symlink_like_a_real_link(tmp_path: Path) -> None:
    # A microvm guest's symlink lands on the host as a file holding its target.
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    digest = sha(b"payload")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"payload")
    for rel, target in (("results/out.nc", blob), ("escape", work / "real.txt")):
        pseudo = put(work, rel, str(target).encode(), mtime_s=1_500_000_000)
        plant_guest_stat(
            pseudo, uid=os.getuid(), gid=os.getgid(), mode=stat.S_IFLNK | 0o777
        )
    put(work, "real.txt", b"r")

    rows = {r.path: r for r in walk(work, tier).files}
    assert sorted(rows) == ["real.txt", "results/out.nc"]
    out = rows["results/out.nc"]
    assert (out.hash, out.size, out.mtime_ns, out.source) == (
        digest,
        7,
        1_500_000_000 * 10**9,
        blob,
    )


def test_the_racy_cutoff_comes_from_the_filesystem_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"a")
    monkeypatch.setattr(time, "time_ns", lambda: 4 * 10**18)
    walk(work, tier)
    saved = json.loads((work / ".pypsa-app/state/walk.json").read_text())
    assert saved["written_ns"] < 3 * 10**18


def test_walk_exclude_patterns_drop_the_paths_under_them(tmp_path: Path) -> None:
    put(tmp_path, "a.txt", b"a")
    put(tmp_path, "r/one.record/data.bin", b"1")
    put(tmp_path, "r/two.txt", b"2")

    rows = walk(tmp_path, tmp_path / "tier", exclude=("*.record",)).files

    assert [r.path for r in rows] == ["a.txt", "r/two.txt"]


@pytest.mark.parametrize("pattern", ["runs", "*.yaml"])
def test_no_exclude_pattern_drops_the_files_of_a_run(
    tmp_path: Path, pattern: str
) -> None:
    run_id = uuid.UUID(int=1)
    kept = [run_config_path(run_id), run_record_path(run_id)]
    for rel in kept:
        put(tmp_path, rel, b"a")
    put(tmp_path, "runs/mine/note.yaml", b"n")

    result = walk(tmp_path, tmp_path / "tier", exclude=(pattern,))

    assert [r.path for r in result.files] == kept


def test_an_excluded_runs_folder_is_not_listed_as_empty(tmp_path: Path) -> None:
    put(tmp_path, "runs/note.txt", b"n")

    assert walk(tmp_path, tmp_path / "tier", exclude=("runs",)).entries == []


def test_an_absolute_in_tree_link_is_stored_relative(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "results/a.csv", b"a")
    (work / "sub").mkdir()
    (work / "sub/abs").symlink_to(work.resolve() / "results/a.csv")
    (work / "sub/rel").symlink_to("../results/a.csv")

    result = walk(work, tier)

    assert {(e.path, e.kind, e.target) for e in result.entries} == {
        ("sub/abs", "link", "../results/a.csv"),
        ("sub/rel", "link", "../results/a.csv"),
    }
    assert result.skipped == []


def test_a_link_leaving_the_root_through_a_chain_is_skipped(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (work / "hop").symlink_to("../elsewhere")
    (work / "via").symlink_to("hop")

    result = walk(work, tier)

    assert result.entries == []
    assert {(s.path, s.reason) for s in result.skipped} == {
        ("hop", "outside_root"),
        ("via", "outside_root"),
    }


def test_links_to_the_root_or_an_excluded_path_are_skipped(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    (work / ".git").mkdir(parents=True)
    (work / "root").symlink_to(".")
    (work / "git").symlink_to(".git")

    result = walk(work, tier)

    assert result.entries == []
    assert {s.reason for s in result.skipped} == {"outside_root"}


def test_a_link_named_like_a_folder_holding_an_excluded_path_is_skipped(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "meta/log.txt", b"x")
    (work / ".snakemake").symlink_to("meta")
    (work / "latest").symlink_to("meta")

    result = walk(work, tier)

    assert [e.path for e in result.entries] == ["latest"]
    assert {(s.path, s.reason) for s in result.skipped} == {
        (".snakemake", "outside_root")
    }


def test_a_link_chain_to_an_unfetched_lazy_blob_is_kept(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    blob = put(tier, f"objects/{sha(b'p')[:2]}/{sha(b'p')}", b"p")
    (work / "data").mkdir(parents=True)
    (work / "data/f.bin").symlink_to(blob)
    walk(work, tier)
    blob.unlink()
    (work / "alias").symlink_to("data/f.bin")
    (work / "latest").symlink_to("alias")
    (work / "gone").symlink_to("missing")
    (work / "via").symlink_to("gone")
    (work / "loop").symlink_to("loop2")
    (work / "loop2").symlink_to("loop")

    result = walk(work, tier)

    assert by_path(result.files) == {"data/f.bin": sha(b"p")}
    assert [e.path for e in result.entries] == ["alias", "latest"]
    assert {(s.path, s.reason) for s in result.skipped} == {
        ("gone", "dangling"),
        ("via", "dangling"),
        ("loop", "dangling"),
        ("loop2", "dangling"),
    }


def test_an_absolute_link_to_a_tier_linked_file_names_that_file(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    blob = put(tier, f"objects/{sha(b'y')[:2]}/{sha(b'y')}", b"y")
    (work / "data").mkdir(parents=True)
    (work / "data/y.nc").symlink_to(blob)
    (work / "abs").symlink_to(work.resolve() / "data/y.nc")
    (work / "rel").symlink_to("data/y.nc")
    put(tmp_path, "outside/z.nc", b"")
    (tmp_path / "outside/z.nc").unlink()
    (tmp_path / "outside/z.nc").symlink_to(blob)
    (work / "ext").symlink_to(tmp_path.resolve() / "outside")
    (work / "via-ext").symlink_to(work.resolve() / "ext/z.nc")

    result = walk(work, tier)

    assert {(e.path, e.target) for e in result.entries} == {
        ("abs", "data/y.nc"),
        ("rel", "data/y.nc"),
    }
    assert {(s.path, s.reason) for s in result.skipped} == {
        ("ext", "outside_root"),
        ("via-ext", "outside_root"),
    }


def test_the_state_keeps_folders_and_links_under_other(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"a")
    (work / "empty").mkdir()
    (work / "l").symlink_to("a.txt")

    walk(work, tier)

    assert load_other(work) == {"empty": ["dir"], "l": ["link", "a.txt"]}
    assert set(load_state(work)[1]) == {"a.txt"}
    assert load_other(tmp_path / "none") == {}


def test_the_root_and_non_empty_folders_get_no_entry(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    assert walk(work, tier).entries == []
    put(work, "d/a.txt", b"a")
    assert walk(work, tier).entries == []


def test_a_dotdot_after_a_link_keeps_the_os_destination(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "sub/deep/keep", b"k")
    put(work, "sub/file", b"right")
    put(work, "file", b"wrong")
    (work / "alias").symlink_to("sub/deep")
    (work / "l").symlink_to("alias/../file")
    assert (work / "l").read_bytes() == b"right"

    links = {e.path: e.target for e in walk(work, tier).entries if e.kind == "link"}

    stored = os.path.normpath(work / links["l"])
    assert Path(stored).read_bytes() == b"right", links["l"]


def test_a_guest_link_through_a_guest_link_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "data/a.txt", b"a")
    pseudo = {
        put(work, "alias", b"data"): "data",
        put(work, "out", b"alias/a.txt"): "alias/a.txt",
    }
    monkeypatch.setattr(walk_mod, "guest_symlink_target", lambda p: pseudo.get(p))
    monkeypatch.setattr(
        walk_mod,
        "raw_link_target",
        lambda name, _st, dir_fd: pseudo.get(work / name),
    )

    result = walk(work, tier)

    links = {e.path: e.target for e in result.entries if e.kind == "link"}
    assert links.get("alias") == "data"
    assert links.get("out") == "alias/a.txt", result.skipped


def test_an_absolute_link_under_the_real_root_survives_a_linked_workdir(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a").write_text("a")
    view = tmp_path / "view"
    view.symlink_to(real)
    (real / "l").symlink_to(real / "a")

    result = walk(view, tmp_path / "tier")

    assert [(e.path, e.target) for e in result.entries] == [("l", "a")]


def test_the_row_limits_are_the_stores() -> None:
    assert TypeAdapter(PathText).json_schema()["maxLength"] == MAX_PATH_CHARS
    assert TypeAdapter(LinkTarget).json_schema()["maxLength"] == MAX_LINK_CHARS


@pytest.mark.parametrize(
    ("path", "problem"),
    [("a" * 512, None), ("a" * 513, "invalid"), ("a\udcff", "invalid")],
    ids=["at-limit", "over-limit", "not-utf8"],
)
def test_path_problem_refuses_what_the_store_cannot_hold(
    path: str, problem: str | None
) -> None:
    assert path_problem(path) == problem


def test_a_backslash_path_is_skipped_as_invalid(tmp_path: Path) -> None:
    work = tmp_path / "work"
    put(work, "ok/f", b"f")
    (work / "bad\\name").mkdir()
    put(work, "bad\\file", b"x")
    (work / "ok" / "l").symlink_to("f")
    put(work, "ok\\f", b"g")
    (work / "back").symlink_to("ok\\f")

    result = walk(work, tmp_path / "tier")

    for row in [*result.files, *result.entries]:
        _check_path(row.path)
    assert {s.path for s in result.skipped if s.reason == "invalid"} == {
        "bad\\name",
        "bad\\file",
        "ok\\f",
        "back",
    }


def test_a_link_to_a_tier_link_counts_through_a_linked_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    digest = "aa" + "0" * 62
    blob = real / "tier" / "objects" / "aa" / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"x")
    (real / "work").mkdir()
    (real / "work" / "data").symlink_to(f"../tier/objects/aa/{digest}")
    (real / "work" / "out").symlink_to("data")
    view = tmp_path / "view"
    view.symlink_to(real)

    result = walk(view / "work", view / "tier", hasher=lambda _file, _rel: digest)

    assert result.skipped == []
    assert {e.path for e in result.entries} | {f.path for f in result.files} >= {
        "data",
        "out",
    }


def test_repro_lazy_link_through_a_guest_pseudo_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    blob = put(tier, f"objects/{sha(b'p')[:2]}/{sha(b'p')}", b"p")
    target = f"../tier/objects/{sha(b'p')[:2]}/{sha(b'p')}"
    pseudo = {put(work, "data", target.encode()): target}
    monkeypatch.setattr(walk_mod, "guest_symlink_target", lambda p: pseudo.get(p))
    real = walk_mod.raw_link_target
    monkeypatch.setattr(
        walk_mod,
        "raw_link_target",
        lambda name, st, dir_fd: (
            pseudo.get(work / name) or real(name, st, dir_fd=dir_fd)
        ),
    )
    (work / "out").symlink_to("data")
    first = walk(work, tier)
    assert [e.path for e in first.entries] == ["out"], first.skipped
    blob.unlink()

    result = walk(work, tier)

    assert by_path(result.files) == {"data": sha(b"p")}
    assert [e.path for e in result.entries] == ["out"], result.skipped


@pytest.mark.parametrize("dot_git", ["sub/.git/config", "sub/.git", "sub/.GIT/config"])
def test_walk_leaves_a_nested_git_out_silently(tmp_path: Path, dot_git: str) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, dot_git, b"gitdir: ../x")
    put(work, "sub/f", b"f")

    result = walk(work, tier)

    assert [r.path for r in result.files] == ["sub/f"]
    assert (result.entries, result.skipped) == ([], [])


def test_walk_excludes_in_any_case_and_keeps_git_like_names(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, ".PYPSA-APP/state/walk.json", b"x")
    for rel in (".gitignore", "sub/.gitmodules", "sub/.gitattributes", "sub/.github/w"):
        put(work, rel, b"x")
    (work / ".Snakemake").symlink_to("sub")

    result = walk(work, tier)

    assert [r.path for r in result.files] == [
        ".gitignore",
        "sub/.gitattributes",
        "sub/.github/w",
        "sub/.gitmodules",
    ]
    assert result.entries == []
    assert [(s.path, s.reason) for s in result.skipped] == [
        (".Snakemake", "outside_root")
    ]


def no_skip(_path: str) -> bool:
    return False


def test_walk_live_rehashes_nothing_and_leaves_the_walk_state_alone(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    walked = put(work, "walked.txt", b"aaaa")
    walk(work, tier)
    later = put(work, "later.txt", b"cccc")
    state = (work / ".pypsa-app/state/walk.json").read_bytes()
    first = walk_live(work, tier, skip=no_skip)

    # With size, mtime and inode unchanged, a cached hash beats the new bytes.
    for path in (walked, later):
        path.write_bytes(b"bbbb")
        os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)
    second = walk_live(work, tier, skip=no_skip)

    expected = {"walked.txt": sha(b"aaaa"), "later.txt": sha(b"cccc")}
    assert by_path(first.files) == expected
    assert by_path(second.files) == expected
    assert (work / ".pypsa-app/state/walk.json").read_bytes() == state


@pytest.mark.parametrize("digest", _FORGED, ids=repr)
def test_walk_live_ignores_a_forged_hash_cache(tmp_path: Path, digest: object) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"aaaa")
    walk_live(work, tier, skip=no_skip)
    _forge(work / ".pypsa-app/state/inputs.json", "a.txt", digest)
    rows = walk_live(work, tier, skip=no_skip).files
    assert by_path(rows) == {"a.txt": sha(b"aaaa")}


def test_walk_live_goes_on_from_the_hashes_of_a_stopped_walk(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    for name in ("a.txt", "b.txt", "c.txt"):
        put(work, name, name.encode())
    hashed: list[str] = []

    def one_per_walk(file: BinaryIO, rel: str) -> str:
        if hashed:
            raise RuntimeError
        hashed.append(rel)
        return hash_open(file)

    for name in ("a.txt", "b.txt"):
        with pytest.raises(RuntimeError):
            walk_live(work, tier, skip=no_skip, hasher=one_per_walk)
        assert hashed == [name]
        hashed.clear()

    result = walk_live(work, tier, skip=no_skip, hasher=one_per_walk)

    assert hashed == ["c.txt"]
    assert len(result.files) == 3


def test_walk_live_keeps_the_hashes_of_what_another_walk_skips(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"a")
    put(work, "results/old.nc", b"old")
    walk_live(work, tier, skip=no_skip)
    walk_live(work, tier, skip=lambda path: path == "results/")
    hashed: list[str] = []

    def record(file: BinaryIO, rel: str) -> str:
        hashed.append(rel)
        return hash_open(file)

    walk_live(work, tier, skip=no_skip, hasher=record)

    assert hashed == []


def test_walk_live_forgets_the_hash_of_a_deleted_file(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"a")
    gone = put(work, "gone.txt", b"g")
    walk_live(work, tier, skip=no_skip)
    gone.unlink()
    walk_live(work, tier, skip=no_skip)

    saved = json.loads((work / ".pypsa-app/state/inputs.json").read_text())
    assert set(saved["entries"]) == {"a.txt"}


def test_walk_live_leaves_out_what_vanishes_during_the_scan(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"a")
    put(work, "gone.txt", b"g")
    put(work, "gone_dir/x.txt", b"x")

    def vanish(path: str) -> bool:
        if path == "gone.txt":
            (work / "gone.txt").unlink()
        if path == "gone_dir/":
            shutil.rmtree(work / "gone_dir")
        return False

    result = walk_live(work, tier, skip=vanish)

    assert by_path(result.files) == {"a.txt": sha(b"a")}
    assert result.skipped == []


def test_walk_live_skips_folders_deeper_than_the_stack(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "data/a.txt", b"a")
    folder = work
    with skip_if_name_refused():
        for _ in range(1200):
            folder /= "d"
            folder.mkdir()

    result = walk_live(work, tier, skip=no_skip)

    assert by_path(result.files) == {"data/a.txt": sha(b"a")}
    assert [(s.path, s.reason) for s in result.skipped] == [
        ("/".join("d" * 129), "invalid")
    ]


def test_walk_live_never_enters_a_skipped_folder(tmp_path: Path) -> None:
    work, tier, outside = tmp_path / "work", tmp_path / "tier", tmp_path / "outside"
    outside.mkdir()
    put(work, "logs/run.log", b"log")
    put(work, "data/logs", b"a file")
    (work / "results").symlink_to(outside)
    asked: list[str] = []

    def skip(path: str) -> bool:
        asked.append(path)
        return path in ("logs/", "results/")

    result = walk_live(work, tier, skip=skip)

    assert [r.path for r in result.files] == ["data/logs"]
    assert result.skipped == []
    assert "logs/run.log" not in asked


def test_walk_live_writes_no_cache_through_a_linked_state_folder(
    tmp_path: Path,
) -> None:
    work, tier, outside = tmp_path / "work", tmp_path / "tier", tmp_path / "outside"
    outside.mkdir()
    put(work, "a.txt", b"a")
    (work / ".pypsa-app").mkdir()
    (work / ".pypsa-app/state").symlink_to(outside)

    result = walk_live(work, tier, skip=no_skip)

    assert by_path(result.files) == {"a.txt": sha(b"a")}
    assert list(outside.iterdir()) == []


def test_walk_live_keeps_a_repointed_link_whose_blob_left_the_tier(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    old = put(tier, f"objects/{sha(b'old')[:2]}/{sha(b'old')}", b"old")
    new = put(tier, f"objects/{sha(b'newer')[:2]}/{sha(b'newer')}", b"newer")
    work.mkdir()
    link = work / "x.nc"
    link.symlink_to(old)
    walk(work, tier)
    link.unlink()
    link.symlink_to(new)
    walk_live(work, tier, skip=no_skip)
    new.unlink()

    result = walk_live(work, tier, skip=no_skip)

    assert [(r.path, r.hash, r.size) for r in result.files] == [
        ("x.nc", sha(b"newer"), len(b"newer"))
    ]
    assert result.skipped == []


def _walk_live(workdir: Path, tier: Path) -> WalkResult:
    return walk_live(workdir, tier, skip=no_skip)


@pytest.mark.parametrize("scan", [walk, _walk_live], ids=["walk", "walk_live"])
def test_a_folder_swapped_for_a_host_link_while_hashing_stays_the_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scan: Callable[[Path, Path], WalkResult],
) -> None:
    work, tier, outside = tmp_path / "work", tmp_path / "tier", tmp_path / "outside"
    for name in ("a.txt", "b.txt", "sub/c.txt"):
        put(work, f"data/{name}", b"ours")
    for name in ("a.txt", "b.txt", "sub/c.txt", "sub/secret.txt"):
        put(outside, name, b"host")
    swap_while_hashing(monkeypatch, work / "data", outside)

    result = scan(work, tier)

    assert (work / "data").is_symlink()
    assert by_path(result.files) == dict.fromkeys(
        ["data/a.txt", "data/b.txt", "data/sub/c.txt"], sha(b"ours")
    )
    assert (result.entries, result.skipped) == ([], [])


@pytest.mark.parametrize("scan", [walk, _walk_live], ids=["walk", "walk_live"])
def test_a_folder_swapped_before_it_is_entered_is_a_skipped_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scan: Callable[[Path, Path], WalkResult],
) -> None:
    work, tier, outside = tmp_path / "work", tmp_path / "tier", tmp_path / "outside"
    put(work, "a.txt", b"ours")
    put(work, "data/b.txt", b"ours")
    put(outside, "secret.txt", b"host")
    swap_while_hashing(monkeypatch, work / "data", outside)

    result = scan(work, tier)

    assert by_path(result.files) == {"a.txt": sha(b"ours")}
    assert [(s.path, s.reason) for s in result.skipped] == [("data", "outside_root")]


def _swap_before_open(
    monkeypatch: pytest.MonkeyPatch, name: str, path: Path, outside: Path
) -> None:
    """Swap `path` right before `name` is opened, after the scan checked its type."""
    real = os.open

    def swap_then_open(target: object, *args: Any, **kwargs: Any) -> int:
        if target == name and not path.is_symlink():
            path.rename(path.parent.parent / "aside")
            path.symlink_to(outside)
        return real(target, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_then_open)


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_what_is_swapped_after_its_check_is_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    work, tier, outside = tmp_path / "work", tmp_path / "tier", tmp_path / "outside"
    put(work, "a.txt", b"ours")
    put(outside, "secret.txt", b"host")
    if kind == "folder":
        put(work, "data/b.txt", b"ours")
        target = outside
    else:
        put(work, "data", b"ours")
        target = outside / "secret.txt"
    _swap_before_open(monkeypatch, "data", work / "data", target)

    result = walk_live(work, tier, skip=no_skip)

    assert (work / "data").is_symlink()
    assert by_path(result.files) == {"a.txt": sha(b"ours")}

    (work / "data").unlink()
    (tmp_path / "aside").rename(work / "data")
    # A publish would take a left out path as deleted, so its walk stops.
    with pytest.raises(OSError, match="data") as stopped:
        walk(work, tier)
    assert stopped.value.filename == str(work / "data")


def test_a_guest_pseudo_link_is_read_through_its_folder(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "data/a.txt", b"a")
    plant_guest_stat(
        put(work, "data/link", b"a.txt"), uid=1000, gid=1000, mode=0o120777
    )

    result = walk(work, tier)

    assert [(e.path, e.target) for e in result.entries] == [("data/link", "a.txt")]


def test_walk_reports_permission_bits_only(tmp_path: Path) -> None:
    work = tmp_path / "work"
    folder = work / "shared"
    folder.mkdir(parents=True)
    file = put(work, "run.sh", b"#!/bin/sh\n")
    # The sticky bit too, macOS can drop setuid and setgid silently.
    folder.chmod(0o3755)
    file.chmod(0o7755)

    result = walk(work, tmp_path / "tier")

    assert [(r.path, r.mode) for r in result.files] == [("run.sh", 0o755)]
    assert [(e.path, e.mode) for e in result.entries] == [("shared", 0o755)]
