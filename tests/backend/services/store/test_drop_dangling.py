import tracemalloc

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.store import SnapshotEntry, SnapshotFile
from pypsa_app.backend.services.store import snapshots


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


def test_a_link_to_a_folder_whose_last_row_drops_is_dropped() -> None:
    merged = {"x": _link("x", "d"), "d/l": _link("d/l", "../z")}
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert merged == {}
    assert conflicts == {"x", "d/l"}


def test_a_link_through_a_dropped_link_is_dropped() -> None:
    merged = {"y": _link("y", "m/f"), "m": _link("m", "gone")}
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert merged == {}
    assert conflicts == {"y", "m"}


def test_links_with_a_destination_stay() -> None:
    file = SnapshotFile(path="d/f", hash="a" * 64, size=1)
    merged = {"d/f": file, "x": _link("x", "d"), "y": _link("y", "x/f")}
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert set(merged) == {"d/f", "x", "y"}
    assert conflicts == set()


def test_a_link_through_a_link_to_a_dropped_row_is_dropped() -> None:
    file = SnapshotFile(path="d/g", hash="a" * 64, size=1)
    merged = {
        "d/g": file,
        "d/f": _link("d/f", "../gone"),
        "x": _link("x", "d"),
        "z": _link("z", "x/f"),
        "w": _link("w", "x/g"),
    }
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert set(merged) == {"d/g", "x", "w"}
    assert conflicts == {"d/f", "z"}


def test_a_link_loop_beneath_a_destination_keeps_the_link() -> None:
    merged = {"a": _link("a", "b"), "b": _link("b", "a"), "y": _link("y", "a/f")}
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert set(merged) == {"a", "b", "y"}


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
