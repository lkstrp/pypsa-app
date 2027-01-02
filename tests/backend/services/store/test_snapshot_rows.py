"""The rows a snapshot may hold, and the merge of a proposal's rows into the hub's."""

import re
import time

import pytest
from pydantic import ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.store import SnapshotEntry, SnapshotFile
from pypsa_app.backend.services.store import snapshots
from tests.support.memory import memory_limit


def _row(path: str, spec: str) -> SnapshotFile | SnapshotEntry:
    """`dir`, `-> target` or a one-digit file content, `@n` sets the mtime."""
    what, _, mtime = spec.partition("@")
    mtime_ns = int(mtime or 5)
    if what == "dir":
        return SnapshotEntry(path=path, kind="dir", mtime_ns=mtime_ns, mode=493)
    if what.startswith("-> "):
        return SnapshotEntry(path=path, kind="link", target=what[3:], mtime_ns=mtime_ns)
    return SnapshotFile(path=path, hash=what * 64, size=1, mtime_ns=mtime_ns, mode=420)


def _rows(specs: dict[str, str]) -> dict[str, SnapshotFile | SnapshotEntry]:
    return {path: _row(path, spec) for path, spec in specs.items()}


@pytest.mark.parametrize(
    ("base", "current", "proposal", "merged", "conflicts"),
    [
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "1", "b": "3"},
            {"a": "4", "b": "2"},
            {"a": "4", "b": "3"},
            [],
            id="a-changed-path-wins-and-an-untouched-one-takes-current",
        ),
        pytest.param(
            {"a": "1"},
            {"a": "1", "h": "2"},
            {"a": "1", "n": "3"},
            {"a": "1", "h": "2", "n": "3"},
            [],
            id="an-added-path-wins",
        ),
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "1", "b": "3"},
            {},
            {"b": "3"},
            ["b"],
            id="a-deletion-holds-unless-the-hub-changed-the-path",
        ),
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "1", "b": "2", "c": "3"},
            {"a": "1"},
            {"a": "1", "c": "3"},
            [],
            id="a-deletion-beside-a-hub-addition",
        ),
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "3", "b": "2"},
            {"a": "1", "b": "4"},
            {"a": "3", "b": "4"},
            [],
            id="changes-on-different-paths",
        ),
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "3", "b": "2"},
            {"a": "3@99", "b": "2"},
            {"a": "3@99", "b": "2"},
            [],
            id="the-identical-change-on-both-sides",
        ),
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "1@99", "b": "2"},
            {"a": "4", "b": "2"},
            {"a": "4", "b": "2"},
            [],
            id="a-change-of-a-path-the-hub-only-touched",
        ),
        pytest.param(
            {"a": "1", "b": "2"},
            {"a": "1@99", "b": "2"},
            {"b": "2"},
            {"b": "2"},
            [],
            id="a-deletion-of-a-path-the-hub-only-touched",
        ),
        pytest.param(
            {"a": "1"},
            {"a": "1", "out/x": "2"},
            {"a": "1", "out": "dir", "keep": "dir", "new": "dir"},
            {"a": "1", "out/x": "2", "keep": "dir", "new": "dir"},
            [],
            id="a-folder-the-hub-filled-is-no-empty-one",
        ),
        pytest.param(
            {},
            {},
            {"z": "dir", "z-a": "1", "z/x": "2"},
            {"z-a": "1", "z/x": "2"},
            [],
            id="a-sibling-sorting-before-the-children-of-a-folder",
        ),
        pytest.param(
            {"d/x": "1", "target/y": "2"},
            {"d/x": "3", "target/y": "2"},
            {"target/y": "2", "d": "-> target"},
            {"target/y": "2", "d": "-> target"},
            ["d", "d/x"],
            id="a-run-link-over-a-folder-the-hub-changed",
        ),
        pytest.param(
            {"d/x": "1", "target/y": "2"},
            {"target/y": "2", "d": "-> target"},
            {"d/x": "4", "target/y": "2"},
            {"d/x": "4", "target/y": "2"},
            ["d", "d/x"],
            id="a-run-file-below-a-hub-link",
        ),
        pytest.param(
            {"a": "1"},
            {"a": "1", "d": "2"},
            {"a": "1", "d/x": "dir"},
            {"a": "1", "d/x": "dir"},
            ["d"],
            id="a-run-folder-below-a-hub-file",
        ),
        pytest.param(
            {"a.txt": "1", "b.txt": "2", "latest": "-> a.txt"},
            {"a.txt": "1", "b.txt": "2", "latest": "-> b.txt"},
            {"a.txt": "1", "b.txt": "2", "latest": "-> a.txt@99", "out": "3"},
            {"a.txt": "1", "b.txt": "2", "latest": "-> b.txt", "out": "3"},
            [],
            id="a-rebuilt-links-new-mtime-does-not-undo-a-hub-retarget",
        ),
        pytest.param(
            {"f": "1", "z": "dir"},
            {"f": "1", "z": "dir", "a": "-> z"},
            {"f": "1"},
            {"f": "1"},
            ["a"],
            id="a-hub-link-to-a-folder-the-run-removed",
        ),
        pytest.param(
            {"f": "1", "z": "dir"},
            {"f": "1", "z": "dir", "a": "-> z", "b": "-> a"},
            {"f": "1"},
            {"f": "1"},
            ["a", "b"],
            id="a-hub-link-to-a-dropped-link",
        ),
    ],
)
def test_a_proposal_merges_by_path_ownership(
    base: dict[str, str],
    current: dict[str, str],
    proposal: dict[str, str],
    merged: dict[str, str],
    conflicts: list[str],
) -> None:
    assert snapshots._merge(_rows(base), _rows(current), _rows(proposal)) == (
        _rows(merged),
        conflicts,
    )


def test_a_merge_of_deep_paths_keeps_the_right_dir_rows() -> None:
    deep = {f"r{i}/" + "/".join("c" * 240): "0" for i in range(2_000)}

    merged, conflicts = snapshots._merge(
        {}, {}, _rows({**deep, "r0": "dir", "empty": "dir"})
    )

    assert "r0" not in merged
    assert "empty" in merged
    assert len(merged) == 2_001
    assert conflicts == []


OUTSIDE = "outside the project or excluded"


@pytest.mark.parametrize(
    ("rows", "detail"),
    [
        *[
            pytest.param({path: "1"}, f"{problem} snapshot path {path!r}", id=path)
            for path, problem in [
                ("/abs", "invalid"),
                ("../up", "invalid"),
                ("a/../b", "invalid"),
                (".git/config", "excluded"),
                (".pixi/x", "excluded"),
                (".snakemake/conda/e", "excluded"),
                ("sub/.git/config", "excluded"),
                (".GIT/hooks/post-checkout", "excluded"),
            ]
        ],
        pytest.param(
            {".git/x": "dir"}, "excluded snapshot path '.git/x'", id="dir-in-git"
        ),
        pytest.param(
            {"sub/.git": "dir"},
            "excluded snapshot path 'sub/.git'",
            id="dir-nested-git",
        ),
        pytest.param(
            {"a": "1", ".pypsa-app": "-> a"},
            "excluded snapshot path '.pypsa-app'",
            id="link-named-pypsa-app",
        ),
        *[
            pytest.param({"a": "1", "l": f"-> {target}"}, detail, id=f"link-{target}")
            for target, detail in [
                ("/etc/hosts", "invalid link target"),
                ("a\\b", "invalid link target"),
                ("x/..", "invalid link target"),
                ("x/../a", "invalid link target"),
                ("a/./../a", "invalid link target"),
                ("../x", OUTSIDE),
                ("../../x", OUTSIDE),
                (".git", OUTSIDE),
                (".snakemake/conda", OUTSIDE),
                ("sub/.git/config", OUTSIDE),
                (".", OUTSIDE),
            ]
        ],
        pytest.param(
            {"a": "1", "d/l": "-> ../../a"}, OUTSIDE, id="link-escaping-below-a-folder"
        ),
        pytest.param({"d/a": "1", "d/l": "-> "}, OUTSIDE, id="link-empty-target"),
        pytest.param(
            {"safe/a": "1", "x": "-> safe", "x/y": "dir"},
            "'x/y' lies beneath a file or link",
            id="dir-beneath-a-link",
        ),
        pytest.param(
            {"safe/a": "1", "x": "-> safe", "x/f": "2"},
            "'x/f' lies beneath a file or link",
            id="file-beneath-a-link",
        ),
        pytest.param(
            {"x": "1", "x/y": "dir"},
            "'x/y' lies beneath a file or link",
            id="dir-beneath-a-file",
        ),
    ],
)
def test_a_row_a_snapshot_may_not_hold_is_refused(
    rows: dict[str, str], detail: str
) -> None:
    built = _rows(rows).values()
    files = [r for r in built if isinstance(r, SnapshotFile)]
    entries = [r for r in built if isinstance(r, SnapshotEntry)]

    with pytest.raises(UnprocessableError, match=re.escape(detail)):
        snapshots._check_files(files, entries)


def test_a_path_listed_twice_is_refused() -> None:
    with pytest.raises(UnprocessableError, match="duplicate paths"):
        snapshots._check_files([_row("a", "1")], [_row("a", "dir")])


@pytest.mark.parametrize("entry", [{"kind": "link"}, {"kind": "dir", "target": "a"}])
def test_an_entry_whose_target_does_not_fit_its_kind_is_refused(
    entry: dict[str, str],
) -> None:
    with pytest.raises(ValidationError, match="a link needs a target and a dir has"):
        SnapshotEntry(path="l", **entry)


def _deep_dirs(
    count: int, segments: int, top: str = ""
) -> dict[str, SnapshotFile | SnapshotEntry]:
    """Folder rows as deep as a path's length allows."""
    tail = "/a" * (segments - 1)
    return {
        path: SnapshotEntry(path=path, kind="dir")
        for path in (f"{top}{i:05d}{tail}" for i in range(count))
    }


def test_checking_many_deep_rows_builds_no_ancestor_lists() -> None:
    entries = list(_deep_dirs(100_000, 254).values())

    start = time.perf_counter()
    snapshots._check_files([], entries)
    elapsed = time.perf_counter() - start

    with memory_limit(200):
        snapshots._check_files([], entries)

    assert elapsed < 5, f"{elapsed:.1f} s"


def test_holding_many_deep_rows_builds_no_ancestor_set() -> None:
    rows = _deep_dirs(100_000, 253, top="h/")

    start = time.perf_counter()
    kept, held = snapshots._hold(rows, rows, ["h"])
    elapsed = time.perf_counter() - start

    with memory_limit(100):
        snapshots._hold(rows, rows, ["h"])

    assert len(kept) == len(held) == 100_000
    assert elapsed < 10, f"{elapsed:.1f} s"


@pytest.mark.parametrize("run_wins", [True, False])
def test_a_leaf_over_many_deep_rows_resolves_fast(*, run_wins: bool) -> None:
    merged = _deep_dirs(50_000, 253, top="h/")
    merged["h"] = _row("h", "1")
    from_run = {"h"} if run_wins else set()
    again = dict(merged)

    start = time.perf_counter()
    conflicts: set[str] = set()
    snapshots._resolve_subtrees(merged, from_run, conflicts)
    elapsed = time.perf_counter() - start

    with memory_limit(20):
        snapshots._resolve_subtrees(again, from_run, set())

    assert conflicts == {"h"}
    assert len(merged) == (1 if run_wins else 50_000)
    assert ("h" in merged) is run_wins
    assert elapsed < 5, f"{elapsed:.1f} s"
