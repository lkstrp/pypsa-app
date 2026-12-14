"""The file host never reaches the database, models, services or the workdir tree."""

import ast
from pathlib import Path

import pypsa_app.backend.filehost as filehost

FORBIDDEN = (
    "pypsa_app.backend.database",
    "pypsa_app.backend.models",
    "pypsa_app.backend.services",
    "pypsa_app.backend.workdir.tree",
)


def _imports(path: Path) -> list[str]:
    names = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
            names += [f"{node.module}.{a.name}" for a in node.names]
    return names


def test_filehost_imports_nothing_off_limits() -> None:
    files = list(Path(filehost.__file__).parent.glob("*.py"))
    assert len(files) >= 6
    bad = [
        (f.name, name)
        for f in files
        for name in _imports(f)
        if name.startswith(FORBIDDEN)
    ]
    assert bad == []
