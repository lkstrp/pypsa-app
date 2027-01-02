import time
import tracemalloc

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.store import SnapshotEntry, SnapshotFile
from pypsa_app.backend.services.store import snapshots
from tests.support.memory import memory_limit


def _link(path: str, target: str) -> SnapshotEntry:
    return SnapshotEntry(path=path, kind="link", target=target)


class _CountingRows(dict):
    """A manifest that counts its full scans."""

    scans = 0

    def __iter__(self):
        self.scans += 1
        return super().__iter__()

    def items(self):
        self.scans += 1
        return super().items()


def test_a_dangling_link_chain_is_dropped_without_rescanning_per_drop() -> None:
    n = 400
    merged = _CountingRows(
        {f"l{i:05d}": _link(f"l{i:05d}", f"l{i + 1:05d}") for i in range(n - 1)}
    )
    merged[f"l{n - 1:05d}"] = _link(f"l{n - 1:05d}", "z")
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert merged == {}
    assert len(conflicts) == n
    assert merged.scans <= 4, f"{merged.scans} scans for a {n}-link chain"


def _file(path: str) -> SnapshotFile:
    return SnapshotFile(path=path, hash="a" * 64, size=1)


@pytest.mark.parametrize(
    ("merged", "kept", "dropped"),
    [
        pytest.param(
            {"x": _link("x", "d"), "d/l": _link("d/l", "../z")},
            set(),
            {"x", "d/l"},
            id="a-link-to-a-folder-whose-last-row-drops",
        ),
        pytest.param(
            {"y": _link("y", "m/f"), "m": _link("m", "gone")},
            set(),
            {"y", "m"},
            id="a-link-through-a-dropped-link",
        ),
        pytest.param(
            {"d/f": _file("d/f"), "x": _link("x", "d"), "y": _link("y", "x/f")},
            {"d/f", "x", "y"},
            set(),
            id="links-with-a-destination-stay",
        ),
        pytest.param(
            {
                "d/g": _file("d/g"),
                "d/f": _link("d/f", "../gone"),
                "x": _link("x", "d"),
                "z": _link("z", "x/f"),
                "w": _link("w", "x/g"),
            },
            {"d/g", "x", "w"},
            {"d/f", "z"},
            id="a-link-through-a-link-to-a-dropped-row",
        ),
        pytest.param(
            {
                "d/f": _file("d/f"),
                "x": _link("x", "d"),
                "y": _link("y", "x/missing"),
                "z": _link("z", "x/f"),
            },
            {"d/f", "x", "z"},
            {"y"},
            id="a-link-through-a-link-to-a-path-that-never-was",
        ),
        pytest.param(
            {"a": _link("a", "b"), "b": _link("b", "a"), "y": _link("y", "a/f")},
            {"a", "b", "y"},
            set(),
            id="a-link-loop-beneath-a-destination-keeps-the-link",
        ),
        pytest.param(
            {"l": _link("l", "l/a"), "y": _link("y", "l/f")},
            {"l", "y"},
            set(),
            id="a-short-self-loop-keeps-the-link",
        ),
        pytest.param(
            {"l": _link("l", "l/" + "a" * 30), "y": _link("y", "l/f")},
            set(),
            {"l", "y"},
            id="a-loop-that-outgrows-the-limit-drops",
        ),
        pytest.param(
            {
                "d/e/l": _link("d/e/l", "../../gone"),
                "x": _link("x", "d/e"),
                "y": _link("y", "d"),
                "z": _link("z", "y"),
            },
            set(),
            {"d/e/l", "x", "y", "z"},
            id="emptied-nested-folders-drop-their-watchers",
        ),
    ],
)
def test_only_links_without_a_destination_are_dropped(
    merged: dict[str, SnapshotEntry | SnapshotFile],
    kept: set[str],
    dropped: set[str],
) -> None:
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert set(merged) == kept
    assert conflicts == dropped


def test_deep_link_destinations_index_in_bounded_memory() -> None:
    deep = "a/" * 500 + "end"
    merged = {f"l{i}": _link(f"l{i}", f"u{i}/{deep}") for i in range(50)}
    conflicts: set[str] = set()

    tracemalloc.start()
    snapshots._drop_dangling(merged, conflicts)
    _size, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(conflicts) == 50
    assert peak < 2_000_000, f"peak {peak} bytes"


def test_a_link_target_longer_than_the_bound_is_refused() -> None:
    with pytest.raises(ValidationError):
        _link("l", "a/" * 600)


def _dropped(merged: dict[str, SnapshotEntry | SnapshotFile]) -> set[str]:
    conflicts: set[str] = set()
    snapshots._drop_dangling(merged, conflicts)
    return conflicts


def test_a_self_referencing_link_with_a_long_target_is_dropped() -> None:
    target = ("l/" + "a/" * 511)[:1024]
    assert len(target) == 1024

    assert _dropped({"l": _link("l", target)}) == {"l"}


@pytest.mark.parametrize(("length", "stays"), [(512, True), (513, False)])
def test_a_destination_over_the_path_limit_dangles(*, length: int, stays: bool) -> None:
    dest = "d/" + "a" * (length - 2)
    # Only `model_construct` can name a row past the limit.
    row = SnapshotFile.model_construct(path=dest, hash="a" * 64, size=1)
    merged = {
        dest: row,
        "direct": _link("direct", dest),
        "x": _link("x", "d"),
        "via": _link("via", "x/" + dest[2:]),
    }

    assert _dropped(merged) == (set() if stays else {"direct", "via"})


def _chain_into(links: int) -> dict[str, SnapshotEntry]:
    merged = {f"c{i}": _link(f"c{i}", f"c{i + 1}" + "/x" * 6) for i in range(39)}
    merged["c39"] = _link("c39", "end")
    for i in range(links):
        merged[f"l{i:06d}"] = _link(f"l{i:06d}", f"c0/s{i}")
    return merged


def test_many_links_into_a_long_chain_resolve_fast() -> None:
    merged = _chain_into(100_000)

    start = time.perf_counter()
    _dropped(merged)
    elapsed = time.perf_counter() - start

    assert elapsed < 30, f"{elapsed:.1f} s"


def test_links_into_a_long_chain_resolve_in_bounded_memory() -> None:
    merged = _chain_into(10_000)

    with memory_limit(50):
        _dropped(merged)


def test_many_deep_folders_beside_a_link_build_no_ancestor_lists() -> None:
    merged: dict[str, SnapshotEntry] = {
        path: SnapshotEntry(path=path, kind="dir")
        for path in (f"{i:05d}" + "/a" * 253 for i in range(100_000))
    }
    merged["l"] = _link("l", "gone")

    with memory_limit(200):
        dropped = _dropped(merged)

    assert dropped == {"l"}
