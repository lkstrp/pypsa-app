"""Tests for the context tree loader, over fixture trees and the packaged tree."""

import shutil
from pathlib import Path

import pytest

from pypsa_app.backend.agent.tree import (
    CONTEXT_ROOT,
    TREE,
    Tree,
    TreeError,
    load_tree,
)

FIXTURES = Path(__file__).parents[2] / "fixtures" / "context"


def test_tree_module_and_root_resolve() -> None:
    """A sanity check that the tree.py module and context/ data dir coexist."""
    assert isinstance(TREE, Tree)
    assert CONTEXT_ROOT.is_dir()
    assert not (CONTEXT_ROOT.parent / "context.py").exists()


# --- valid fixture tree ----------------------------------------------------


def test_valid_fixture_loads() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert tree.family_ids == {"demo"}
    assert tree.family("demo") == "Demo family text."
    assert tree.family_off("demo") == "Demo family is off."

    assert tree.fragment_names == {"halt", "braces"}


def test_family_lookups() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TreeError):
        tree.family("nope")
    assert tree.family_off("nope") is None


def test_family_without_off_text_has_none(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    shutil.copytree(FIXTURES / "valid", root)
    (root / "families" / "demo.off.md").unlink()
    tree = load_tree(root)
    assert tree.family_off("demo") is None
    assert tree.family("demo")


def test_tree_mappings_are_read_only() -> None:
    """The mappings are `MappingProxyType`, not plain dicts, so a caller
    cannot mutate the shared tree through them."""
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TypeError):
        tree.fragments["halt"] = "x"
    with pytest.raises(TypeError):
        tree.families["demo"] = "x"


def test_render_substitutes_and_raises_on_missing_value() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert "x" in tree.render("halt", reason="x")
    with pytest.raises(TreeError):
        tree.render("halt")


def test_render_unknown_fragment_raises() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TreeError):
        tree.render("nope")


def test_render_braces_survive() -> None:
    """A fragment with no placeholders passes through unchanged, JSON braces
    included: string.Template only touches $identifiers."""
    tree = load_tree(FIXTURES / "valid")
    assert '{"version": 1, "option": {}}' in tree.render("braces")


def test_tree_without_families_dir_has_empty_family_mappings(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    tree = load_tree(root)
    assert tree.family_ids == frozenset()
    assert tree.fragment_names == frozenset()


# --- broken fixtures ---------------------------------------------------------

_BROKEN: list[tuple[str, str]] = [
    ("broken-orphan-off-text", "x.off.md"),
    ("broken-invalid-template", "stray-dollar.md"),
]


@pytest.mark.parametrize(("fixture_name", "mentions"), _BROKEN)
def test_broken_fixture_raises_tree_error(fixture_name: str, mentions: str) -> None:
    with pytest.raises(TreeError) as exc_info:
        load_tree(FIXTURES / fixture_name)
    assert mentions in str(exc_info.value)


def test_broken_fixture_directories_are_all_exercised() -> None:
    """Every tests/fixtures/context/broken-* directory has a matching test above."""
    on_disk = {p.name for p in FIXTURES.iterdir() if p.name.startswith("broken-")}
    covered = {name for name, _ in _BROKEN}
    assert on_disk == covered


# --- packaged tree -----------------------------------------------------------


def test_packaged_tree_carries_the_report_and_specs_families() -> None:
    specs = TREE.family("study_specs")
    assert ".pypsa-app/ inside the project directory is app state" in specs
    reports = TREE.family("documents")
    assert "edit_report" in reports
    assert "Findings" not in reports
    assert "### <headline>" in reports
    assert "create_report" in reports
    assert "::chart{...}" in reports


def test_the_study_specs_fragment_takes_the_specs_block() -> None:
    assert "SPECS-BLOCK" in TREE.render("study-specs", specs="SPECS-BLOCK")
