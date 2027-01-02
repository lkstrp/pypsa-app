"""YAML is parsed by `boundedyaml`, checked with `ast` over the source tree.

The allowlisted files read only what an operator or the package writes. A file a
project, a run or a cluster account can write goes through `load_yaml`.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import (
    SRC_ROOT,
    bindings,
    dotted,
    parse,
    py_files,
    resolve,
    where,
)

if TYPE_CHECKING:
    from pathlib import Path

LOADER_PACKAGE = SRC_ROOT / "boundedyaml"
ALLOWED = frozenset(
    SRC_ROOT / name
    for name in (
        "knowledge/cards.py",
        "knowledge/registry.py",
        "pypsa_app/backend/schemas/katalog.py",
        "pypsa_app/backend/services/runs/backends_file.py",
        "pypsa_app/backend/settings/model.py",
    )
)
READERS = frozenset(
    f"{kind}{suffix}"
    for kind in ("load", "safe_load", "full_load", "unsafe_load", "compose")
    for suffix in ("", "_all")
) | {"parse", "scan", "*"}


def _reads_yaml(origin: str | None) -> bool:
    """Whether the dotted `origin` names a `yaml` reader function or loader class."""
    if not origin or origin.split(".")[0] != "yaml":
        return False
    name = origin.split(".")[-1]
    return name in READERS or name.endswith(("Loader", "Parser"))


def _uses(path: Path) -> list[str]:
    tree = parse(path)
    bound = bindings(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            origins = [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Name | ast.Attribute):
            origins = [resolve(dotted(node), bound)]
        else:
            continue
        found += [
            f"{where(path, node)} uses {origin}"
            for origin in origins
            if _reads_yaml(origin)
        ]
    return found


def test_only_the_bounded_loader_parses_yaml() -> None:
    offenders = [
        use
        for path in py_files(SRC_ROOT)
        if path not in ALLOWED and not path.is_relative_to(LOADER_PACKAGE)
        for use in _uses(path)
    ]
    assert not offenders, f"read YAML through boundedyaml.load_yaml: {offenders}"


def test_every_allowlisted_file_still_parses_yaml() -> None:
    stale = sorted(str(path) for path in ALLOWED if not _uses(path))
    assert not stale, f"drop these from the allowlist: {stale}"


def test_the_guard_sees_each_way_in(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import yaml\n"
        "import yaml as y\n"
        "from yaml import safe_load\n"
        "yaml.safe_load('')\n"
        "y.compose_all('')\n"
        "class Mine(yaml.SafeLoader): ...\n"
        "yaml.safe_dump({})\n"
        "yaml.YAMLError\n"
    )

    assert sorted(use.split(":")[-1] for use in _uses(sample)) == [
        "3 uses yaml.safe_load",
        "4 uses yaml.safe_load",
        "5 uses yaml.compose_all",
        "6 uses yaml.SafeLoader",
    ]
