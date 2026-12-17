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


def test_packages_exist() -> None:
    for name in (*_PACKAGES, "store"):
        assert _package_files(name), f"console/{name}/ has no modules"
    for name in _SHARED:
        assert (_ROOT / f"{name}.py").exists(), f"console/{name}.py is missing"


def test_evals_never_imports_api() -> None:
    assert not _violations(_package_files("evals"), ("api",))


def test_ingest_imports_neither_evals_nor_api() -> None:
    assert not _violations(_package_files("ingest"), ("evals", "api"))


def test_store_imports_no_package() -> None:
    assert not _violations(_package_files("store"), _PACKAGES)


@pytest.mark.parametrize("name", _SHARED)
def test_shared_modules_import_no_package(name: str) -> None:
    assert not _violations([_ROOT / f"{name}.py"], (*_PACKAGES, "store"))
