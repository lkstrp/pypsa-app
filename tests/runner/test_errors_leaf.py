"""`runner._errors` is a leaf: its source imports nothing from `runner`."""

import ast
from pathlib import Path

import runner._errors


def _runner_imports(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] if node.level == 0 else ["." * node.level]
        else:
            continue
        found += [n for n in names if n.startswith(".") or n.split(".")[0] == "runner"]
    return found


def test_errors_imports_nothing_from_runner() -> None:
    source = Path(runner._errors.__file__).read_text()
    assert _runner_imports(source) == []


def test_runner_imports_catches_runner_import() -> None:
    assert _runner_imports(
        "from runner._models import X\nimport runner\nfrom . import y"
    ) == [
        "runner._models",
        "runner",
        ".",
    ]
