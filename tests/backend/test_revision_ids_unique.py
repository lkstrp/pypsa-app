"""Every migration file declares its own revision id."""

import ast
from collections import Counter
from pathlib import Path

VERSIONS = Path(__file__).parents[2] / "src/pypsa_app/backend/alembic/versions"


def _revision(path: Path) -> str:
    for node in ast.parse(path.read_text()).body:
        if (
            isinstance(node, ast.AnnAssign)
            and getattr(node.target, "id", "") == "revision"
        ):
            return node.value.value
    raise AssertionError(path)


def test_revision_ids_are_unique() -> None:
    counts = Counter(_revision(p) for p in VERSIONS.glob("[0-9]*.py"))
    assert [r for r, n in counts.items() if n > 1] == []
