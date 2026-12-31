"""Every route that streams a response releases its database session first.

FastAPI closes a request's session only once the response has ended, so a
streaming route that skips `release_db` pins a pooled connection for as long as
its client reads. Reports `path:line: function`.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import SRC_ROOT, bindings, dotted, parse, py_files, where

if TYPE_CHECKING:
    from pathlib import Path

BACKEND = SRC_ROOT / "pypsa_app" / "backend"

STREAMING = frozenset({"StreamingResponse", "FileResponse", "EventStreamResponse"})

# A new streaming route is added here.
STREAMING_ROUTES = {
    "download_project_history",
    "export_network",
    "get_object",
    "stream_run_logs",
    "stream_session",
}

type Function = ast.FunctionDef | ast.AsyncFunctionDef


def _functions(tree: ast.AST) -> list[Function]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    ]


def _leaf(node: ast.AST | None, bound: dict[str, str]) -> str:
    """The last part of the name `node` spells, an import alias undone."""
    name = dotted(node) if node is not None else None
    if name is None:
        return ""
    return bound.get(name, name).rpartition(".")[2]


def _names_streaming(annotation: ast.expr | None, bound: dict[str, str]) -> bool:
    return annotation is not None and any(
        _leaf(node, bound) in STREAMING for node in ast.walk(annotation)
    )


def builders(root: Path) -> set[str]:
    """The functions under `root` annotated to return a streaming response."""
    return {
        function.name
        for path in py_files(root)
        for function in _functions(parse(path))
        if _names_streaming(function.returns, bindings(parse(path)))
    }


def _declares_stream(function: Function, bound: dict[str, str]) -> bool:
    return _names_streaming(function.returns, bound) or any(
        keyword.arg == "response_class" and _names_streaming(keyword.value, bound)
        for decorator in function.decorator_list
        if isinstance(decorator, ast.Call)
        for keyword in decorator.keywords
    )


def _releases(call: ast.Call, bound: dict[str, str]) -> bool:
    names = [_leaf(node, bound) for node in (call.func, *call.args)]
    return names in (["release_db", "db"], ["run_in_threadpool", "release_db", "db"])


def scan(root: Path, building: set[str]) -> tuple[set[str], list[str]]:
    """The streaming functions under `root`, and `path:line: name` of each that
    does not release its session on a line before its first streaming call."""
    streaming: set[str] = set()
    failures: list[str] = []
    for path in py_files(root):
        tree = parse(path)
        bound = bindings(tree)
        for function in _functions(tree):
            calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
            opened = [
                call.lineno
                for call in calls
                if _leaf(call.func, bound) in STREAMING | building
            ]
            if not opened and not _declares_stream(function, bound):
                continue
            streaming.add(function.name)
            released = [call.lineno for call in calls if _releases(call, bound)]
            if not released or (opened and min(released) >= min(opened)):
                failures.append(f"{where(path, function)}: {function.name}")
    return streaming, failures


def test_every_streaming_route_releases_its_session_first() -> None:
    streaming, failures = scan(
        BACKEND / "api" / "routes", builders(BACKEND / "services")
    )

    assert failures == []
    assert streaming == STREAMING_ROUTES


def _scan_source(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "routes.py"
    path.write_text(body)
    return scan(tmp_path, {"export_response"})[1]


def test_a_stream_without_a_release_is_flagged(tmp_path: Path) -> None:
    body = "def get(db):\n    return StreamingResponse(rows())\n"

    assert _scan_source(tmp_path, body) == [f"{tmp_path}/routes.py:1: get"]


def test_a_release_after_the_response_is_flagged(tmp_path: Path) -> None:
    body = (
        "def get(db):\n"
        "    res = StreamingResponse(rows())\n"
        "    release_db(db)\n"
        "    return res\n"
    )

    assert _scan_source(tmp_path, body) == [f"{tmp_path}/routes.py:1: get"]


def test_a_route_that_reaches_a_builder_is_flagged(tmp_path: Path) -> None:
    body = "def get(db):\n    return export.export_response(db)\n"

    assert _scan_source(tmp_path, body) == [f"{tmp_path}/routes.py:1: get"]


def test_a_declared_stream_without_a_release_is_flagged(tmp_path: Path) -> None:
    body = (
        "from starlette.responses import StreamingResponse as Stream\n"
        "@router.get('/x', response_class=Stream)\n"
        "def get(db):\n"
        "    return helper(db)\n"
    )

    assert _scan_source(tmp_path, body) == [f"{tmp_path}/routes.py:3: get"]


def test_a_release_before_the_response_passes(tmp_path: Path) -> None:
    body = (
        "async def get(db):\n"
        "    await run_in_threadpool(release_db, db)\n"
        "    return StreamingResponse(rows())\n"
        "def export(db):\n"
        "    release_db(db)\n"
        "    return export_response()\n"
    )

    assert _scan_source(tmp_path, body) == []
