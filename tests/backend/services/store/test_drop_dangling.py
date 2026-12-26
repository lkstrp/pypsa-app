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
