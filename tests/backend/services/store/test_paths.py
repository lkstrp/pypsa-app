"""Sorted prefix lookups over snapshot paths."""

import pytest

from pypsa_app.backend.services.store.paths import LinkIndex, PathIndex, rows_below


@pytest.mark.parametrize(
    ("indexed", "path", "above"),
    [
        pytest.param(["b", "a-b"], "a/x", None, id="no-match"),
        pytest.param([], "a/x", None, id="empty-index"),
        pytest.param(["a"], "a", None, id="the-path-itself"),
        pytest.param(["a", "a/b"], "a/b", "a", id="the-path-itself-below-another"),
        pytest.param(["a/b", "a", "a/b/c"], "a/b/c/d", "a", id="nested-gives-topmost"),
        pytest.param(["a/b", "a/b/c"], "a/b/c/d", "a/b", id="nested-below-the-root"),
        pytest.param(["a", "a-b", "a.b"], "a/b", "a", id="siblings-sorting-between"),
        pytest.param(["a-b", "a.b", "a0"], "a/b", None, id="siblings-only"),
        pytest.param(["a", "a/b", "a/b-c"], "a/c", "a", id="after-a-nested-entry"),
    ],
)
def test_above_is_the_topmost_indexed_path_strictly_above(
    indexed: list[str], path: str, above: str | None
) -> None:
    assert PathIndex(indexed).above(path) == above


@pytest.mark.parametrize(
    ("path", "below"),
    [
        pytest.param("a", ["a/b", "a/b/c"], id="between-siblings"),
        pytest.param("a/b", ["a/b/c"], id="nested"),
        pytest.param("a-b", [], id="a-leaf"),
        pytest.param("c", [], id="absent"),
    ],
)
def test_rows_below_are_the_paths_strictly_beneath(path: str, below: list[str]) -> None:
    paths = sorted(["a", "a-b", "a.b", "a/b", "a/b/c", "a0", "ab"])

    assert [paths[i] for i in rows_below(paths, path)] == below


def test_a_link_index_resolves_each_target_and_finds_the_link_above() -> None:
    links = LinkIndex({"a/l": "../d", "a/l/m": "x", "out": "../up"})

    assert links.dests == {"a/l": "d", "a/l/m": "a/l/x", "out": None}
    assert links.above("a/l/m/f") == "a/l"
    assert links.above("a/l") is None


@pytest.mark.parametrize(
    ("link", "path", "moved"),
    [
        pytest.param("l", "l", "d", id="the-link-itself"),
        pytest.param("l", "l/a/b", "d/a/b", id="beneath-the-link"),
        pytest.param("out", "out/a", None, id="a-dangling-link"),
        pytest.param("l", "l/" + "a" * 510, "d/" + "a" * 510, id="at-the-limit"),
        pytest.param("l", "l/" + "a" * 511, None, id="over-the-limit"),
        pytest.param("long", "long", None, id="a-destination-over-the-limit"),
    ],
)
def test_a_followed_link_keeps_the_rest_of_the_path(
    link: str, path: str, moved: str | None
) -> None:
    links = LinkIndex({"l": "d", "out": "../up", "long": "a" * 513})

    assert links.through(link, path) == moved
