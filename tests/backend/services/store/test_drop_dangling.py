from pypsa_app.backend.schemas.store import SnapshotEntry, SnapshotFile
from pypsa_app.backend.services.store import snapshots


def _link(path: str, target: str) -> SnapshotEntry:
    return SnapshotEntry(path=path, kind="link", target=target)


class _CountingRows(dict):
    """A manifest that counts its full scans."""

    scans = 0

    def __iter__(self):  # noqa: ANN204
        self.scans += 1
        return super().__iter__()

    def items(self):  # noqa: ANN201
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
