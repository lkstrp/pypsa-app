"""Layering of the console packages, checked on the source text with `ast`.

Counts every import, including `TYPE_CHECKING` blocks and function-local ones.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1] / "console"
_PACKAGES = ("evals", "ingest", "api")
_SHARED = ("config", "client", "app_routes", "llm")


def _module_name(path: Path) -> str:
    parts = path.relative_to(_ROOT.parent).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path) -> set[str]:
    """Absolute module names `path` imports, resolving relative imports."""
    package = _module_name(path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def _under(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _violations(sources: list[Path], forbidden: tuple[str, ...]) -> list[str]:
    return sorted(
        f"{_module_name(path)} imports {module}"
        for path in sources
        for module in _imports(path)
        if any(_under(module, f"console.{name}") for name in forbidden)
    )


def _package_files(name: str) -> list[Path]:
    return sorted((_ROOT / name).rglob("*.py"))


@pytest.mark.parametrize(
    ("layer", "above"),
    [
        ("evals", ("api",)),
        ("ingest", ("evals", "api")),
        ("store", _PACKAGES),
        *((f"{name}.py", (*_PACKAGES, "store")) for name in _SHARED),
    ],
)
def test_a_layer_imports_nothing_above_it(layer: str, above: tuple[str, ...]) -> None:
    path = _ROOT / layer
    sources = [path] if path.is_file() else _package_files(layer)
    assert sources, f"console/{layer} has no modules"
    assert not _violations(sources, above)
