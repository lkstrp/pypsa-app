"""Only the database module knows how SQLite and PostgreSQL differ.

Reports ``path:line: rule`` for ``database-name`` (any ``.dialect`` attribute, or an
import of ``sqlalchemy.dialects`` or ``sqlalchemy.ext.compiler``) and ``savepoint``
(any ``.begin_nested`` attribute, which ``database.savepoint`` replaces).
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

import pytest

from tests.structure.walker import SRC_ROOT, parse, py_files

if TYPE_CHECKING:
    from pathlib import Path

PACKAGE = SRC_ROOT / "pypsa_app"
DATABASE_MODULES = ("sqlalchemy.dialects", "sqlalchemy.ext.compiler")
# A trailing slash allows the whole directory.
ALLOWED = {
    "database-name": (
        "backend/database.py",
        "backend/migrations.py",
        "backend/alembic/",
        "backend/services/runs/queries.py",
    ),
    "savepoint": ("backend/database.py",),
}


def _allowed(rule: str, relative: str) -> bool:
    return any(
        relative.startswith(entry) if entry.endswith("/") else relative == entry
        for entry in ALLOWED[rule]
    )


def _imported(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        return [f"{node.module}.{alias.name}" for alias in node.names]
    return []


def _rule(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return {"dialect": "database-name", "begin_nested": "savepoint"}.get(node.attr)
    if any(
        f"{name}.".startswith(f"{module}.")
        for name in _imported(node)
        for module in DATABASE_MODULES
    ):
        return "database-name"
    return None


def check(path: Path, root: Path) -> list[str]:
    relative = path.relative_to(root).as_posix()
    found = {
        (node.lineno, rule)
        for node in ast.walk(parse(path))
        if (rule := _rule(node)) and not _allowed(rule, relative)
    }
    return [f"{path}:{line}: {rule}" for line, rule in sorted(found)]


def test_only_the_database_module_names_the_database() -> None:
    assert [v for p in py_files(PACKAGE) for v in check(p, PACKAGE)] == []


def _module(root: Path, relative: str, body: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("name = db.get_bind().dialect.name", "database-name"),
        ("import sqlalchemy.dialects.sqlite", "database-name"),
        ("from sqlalchemy import dialects", "database-name"),
        ("from sqlalchemy.dialects import postgresql", "database-name"),
        ("from sqlalchemy.dialects.postgresql import insert", "database-name"),
        ("from sqlalchemy.ext.compiler import compiles", "database-name"),
        ("db.begin_nested()", "savepoint"),
    ],
    ids=[
        "attribute",
        "import",
        "from-sqlalchemy",
        "from-dialects",
        "from-one-dialect",
        "compiler",
        "savepoint",
    ],
)
def test_a_violation_is_reported(tmp_path: Path, line: str, rule: str) -> None:
    path = _module(tmp_path, "backend/services/mod.py", f"x = 1\n{line}\n")
    assert check(path, tmp_path) == [f"{path}:2: {rule}"]


@pytest.mark.parametrize(
    "relative",
    [
        "backend/database.py",
        "backend/migrations.py",
        "backend/alembic/versions/0001_initial.py",
        "backend/services/runs/queries.py",
    ],
)
def test_an_allowed_path_may_name_the_database(tmp_path: Path, relative: str) -> None:
    path = _module(tmp_path, relative, "x = engine.dialect.name\n")
    assert check(path, tmp_path) == []


def test_only_the_database_module_may_open_a_raw_savepoint(tmp_path: Path) -> None:
    body = "db.begin_nested()\n"
    database = _module(tmp_path, "backend/database.py", body)
    migrations = _module(tmp_path, "backend/migrations.py", body)
    assert check(database, tmp_path) == []
    assert check(migrations, tmp_path) == [f"{migrations}:1: savepoint"]


def test_other_names_are_not_flagged(tmp_path: Path) -> None:
    path = _module(
        tmp_path, "mod.py", "from sqlalchemy import select\nfrom . import dialects\n"
    )
    assert check(path, tmp_path) == []
