"""No git invocation in `src/pypsa_app` carries a network subcommand.

`clone_worktree` is the exception, which clones and fetches from a local folder
with every other protocol refused.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import SRC_ROOT, parse, py_files, where

if TYPE_CHECKING:
    from pathlib import Path

LOCAL_CLONE = (
    SRC_ROOT / "pypsa_app" / "backend" / "workdir" / "git.py",
    "clone_worktree",
)

REMOTE_ARGS = frozenset({"clone", "fetch", "ls-remote", "pull", "push"})


def _remote_git_args(tree: ast.AST) -> list[ast.Constant]:
    """The string literals naming a remote git argument inside a list, tuple or call."""
    found: list[ast.Constant] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.List | ast.Tuple):
            items = node.elts
        elif isinstance(node, ast.Call):
            items = node.args
        else:
            continue
        found.extend(
            item
            for item in items
            if isinstance(item, ast.Constant)
            and isinstance(item.value, str)
            and item.value in REMOTE_ARGS
        )
    return found


def _local_clone_args(path: Path, tree: ast.Module) -> set[ast.Constant]:
    source, name = LOCAL_CLONE
    return {
        arg
        for node in tree.body
        if path == source and isinstance(node, ast.FunctionDef) and node.name == name
        for arg in _remote_git_args(node)
    }


def test_no_git_remote_argument_in_the_app() -> None:
    offenders = [
        where(path, arg)
        for path in py_files(SRC_ROOT / "pypsa_app")
        for tree in [parse(path)]
        for arg in _remote_git_args(tree)
        if arg not in _local_clone_args(path, tree)
    ]

    assert not offenders, offenders


def test_the_scan_sees_a_remote_argument() -> None:
    tree = ast.parse('run_git(["fetch", "origin", "main"], cwd=dest)')

    assert [arg.value for arg in _remote_git_args(tree)] == ["fetch"]
