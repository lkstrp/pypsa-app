"""No git invocation in `src/pypsa_app` carries a network subcommand."""

from __future__ import annotations

import ast

from tests.structure.walker import SRC_ROOT, parse, py_files, where

REMOTE_ARGS = frozenset({"clone", "fetch", "ls-remote", "pull", "push"})


def _remote_git_args(tree: ast.Module) -> list[ast.Constant]:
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


def test_no_git_remote_argument_in_the_app() -> None:
    offenders = [
        where(path, arg)
        for path in py_files(SRC_ROOT / "pypsa_app")
        for arg in _remote_git_args(parse(path))
    ]

    assert not offenders, offenders


def test_the_scan_sees_a_remote_argument() -> None:
    tree = ast.parse('run_git(["fetch", "origin", "main"], cwd=dest)')

    assert [arg.value for arg in _remote_git_args(tree)] == ["fetch"]
