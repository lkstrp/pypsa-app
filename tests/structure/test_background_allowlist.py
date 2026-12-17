"""The background-work allowlist: where `pypsa_app` may start work outside the queue.

`background_sites` is an AST scan for every raw background site: a call whose
callee ends in `create_task`, `ensure_future`, `add_task` or `run_in_executor`, a
call of `threading.Thread`, `concurrent.futures.ThreadPoolExecutor` or
`starlette.background.BackgroundTask`, a class deriving from `threading.Thread`, and
a parameter annotated `BackgroundTasks`.
`create_task` on a `TaskGroup` bound by `async with` is scoped work, not background
work, and `to_thread` and `gather` never match. Each module's count must equal its
`GRANDFATHERED` entry: counts only shrink, and a stale count fails as loudly as a
new site. A new site needs a deliberate entry, and work lost on a crash belongs on
the durable queue (`pypsa_app.backend.jobs`). Run the module as a script to print
the table.
"""

from __future__ import annotations

import ast
import sys
from collections import Counter
from typing import TYPE_CHECKING

from tests.structure.walker import (
    SRC_ROOT,
    bindings,
    dotted,
    parse,
    py_files,
    resolve,
)

if TYPE_CHECKING:
    from pathlib import Path

SCAN_ROOT = SRC_ROOT / "pypsa_app"
CALLEE_NAMES = frozenset(
    {"create_task", "ensure_future", "add_task", "run_in_executor"}
)
CALL_TARGETS = frozenset(
    {
        "threading.Thread",
        "concurrent.futures.ThreadPoolExecutor",
        "starlette.background.BackgroundTask",
    }
)
THREAD = "threading.Thread"
BACKGROUND_TASKS = frozenset(
    {
        "fastapi.BackgroundTasks",
        "fastapi.background.BackgroundTasks",
        "starlette.background.BackgroundTasks",
    }
)

# Each entry is `structural` (lives as long as its owner) or `lossy, #1320` (work a
# crash drops, to move onto the queue).
GRANDFATHERED: dict[str, int] = {
    "pypsa_app.backend.agent.loop": 1,  # structural: turn pump
    "pypsa_app.backend.agent.turn_job": 2,  # structural: turn extras and stop watch
    "pypsa_app.backend.api.routes.admin.runs": 1,  # lossy, #1320: stop-job
    "pypsa_app.backend.api.routes.admin.users": 2,  # lossy, #1320: email send
    "pypsa_app.backend.api.routes.auth": 6,  # lossy, #1320: email sends
    "pypsa_app.backend.api.routes.projects": 1,  # lossy, #1320: stop-job
    "pypsa_app.backend.api.routes.runs": 2,  # lossy, #1320: stop-job and callback
    "pypsa_app.backend.boot": 3,  # structural: heartbeat, settings watch, worker loop
    "pypsa_app.backend.bucket.tiered": 1,  # structural: blob fill thread
    "pypsa_app.backend.filehost.listener": 1,  # structural: filehost server
    "pypsa_app.backend.jobs.inloop": 2,  # structural: inloop drive
    "pypsa_app.backend.jobs.nudge": 1,  # structural: nudge listener
    "pypsa_app.backend.services.assistant.turn_sink": 1,  # structural: turn pump
    # structural: tile fetch pool, abandoned on deadline
    "pypsa_app.backend.services.charts.osm": 1,
    "pypsa_app.backend.services.networks.export": 1,  # structural: response cleanup
    "pypsa_app.backend.services.networks.reconcile": 1,  # structural: download deadline
    # structural: blob presence pool
    "pypsa_app.backend.services.projects.file_links": 1,
    "pypsa_app.backend.services.runs.compute": 1,  # structural: site fetch thread
    "pypsa_app.backend.services.runs.compute.adapter": 1,  # structural: shell start
    "pypsa_app.backend.services.runs.control": 2,  # lossy, #1320: stop-job, callback
    "pypsa_app.cli": 1,  # structural: browser opener
    "pypsa_app.worker.__main__": 2,  # structural: heartbeat, settings watch
    "pypsa_app.worker.loop": 6,  # structural: worker loop
    "pypsa_app.worker.tick": 1,  # lossy, #1320: tick callback sends
}


def _resolve(node: ast.AST, bound: dict[str, str]) -> str | None:
    return resolve(dotted(node), bound)


def _task_groups(tree: ast.AST) -> set[str]:
    """Names bound by `async with <...>TaskGroup() as <name>`."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncWith):
            continue
        for item in node.items:
            call = item.context_expr
            func = call.func if isinstance(call, ast.Call) else None
            final = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else None
            )
            if final == "TaskGroup" and isinstance(item.optional_vars, ast.Name):
                names.add(item.optional_vars.id)
    return names


def _is_site_call(call: ast.Call, bound: dict[str, str], groups: set[str]) -> bool:
    func = call.func
    final = (
        func.attr
        if isinstance(func, ast.Attribute)
        else func.id
        if isinstance(func, ast.Name)
        else None
    )
    if final in CALLEE_NAMES:
        receiver = func.value if isinstance(func, ast.Attribute) else None
        return not (
            final == "create_task"
            and isinstance(receiver, ast.Name)
            and receiver.id in groups
        )
    return _resolve(func, bound) in CALL_TARGETS


def _annotation_names(annotation: ast.expr) -> list[ast.AST]:
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return []
    return [n for n in ast.walk(annotation) if isinstance(n, ast.Name | ast.Attribute)]


def _injects_background_tasks(
    func: ast.FunctionDef | ast.AsyncFunctionDef, bound: dict[str, str]
) -> int:
    params = [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]
    return sum(
        1
        for arg in params
        if arg.annotation is not None
        and any(
            _resolve(n, bound) in BACKGROUND_TASKS
            for n in _annotation_names(arg.annotation)
        )
    )


def _module(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def background_sites(root: Path = SCAN_ROOT) -> list[tuple[Path, int, str]]:
    """Every raw background site under `root` as `(file, line, module)`."""
    sites: list[tuple[Path, int, str]] = []
    for path in py_files(root):
        tree = parse(path)
        bound = bindings(tree)
        groups = _task_groups(tree)
        module = _module(path, root)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                hits = int(_is_site_call(node, bound, groups))
            elif isinstance(node, ast.ClassDef):
                hits = sum(_resolve(b, bound) == THREAD for b in node.bases)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                hits = _injects_background_tasks(node, bound)
            else:
                continue
            sites.extend((path, node.lineno, module) for _ in range(hits))
    return sites


def current_table(root: Path = SCAN_ROOT) -> Counter[str]:
    return Counter(module for _, _, module in background_sites(root))


def _unlisted(table: Counter[str], allowed: dict[str, int]) -> dict[str, int]:
    return {m: n for m, n in table.items() if m not in allowed}


def test_scanner_counts_each_form_and_skips_scoped_work(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "planted.py").write_text(
        "import asyncio\n"
        "import threading\n"
        "from threading import Thread\n"
        "from fastapi import BackgroundTasks\n"
        "from starlette.background import BackgroundTask\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "async def route(tasks: BackgroundTasks, loop) -> None:\n"
        "    asyncio.create_task(work())\n"
        "    asyncio.ensure_future(work())\n"
        "    tasks.add_task(work)\n"
        "    loop.run_in_executor(None, work)\n"
        "    threading.Thread(target=work)\n"
        "    Thread(target=work)\n"
        "    BackgroundTask(work)\n"
        "    ThreadPoolExecutor(max_workers=1)\n"
        "    async with asyncio.TaskGroup() as tg:\n"
        "        tg.create_task(work())\n"
        "    await asyncio.to_thread(work)\n"
        "    await asyncio.gather(work())\n"
        "class Pump(threading.Thread):\n"
        "    pass\n"
    )
    (pkg / "listed.py").write_text(
        "import asyncio\nasync def f():\n    asyncio.create_task(g())\n"
    )
    lines = sorted(line for _, line, m in background_sites(pkg) if m == "pkg.planted")
    # One line per matched form, the TaskGroup, to_thread and gather lines never count.
    assert lines == [7, 8, 9, 10, 11, 12, 13, 14, 15, 20]
    table = current_table(pkg)
    assert table == Counter({"pkg.planted": 10, "pkg.listed": 1})
    assert _unlisted(table, {"pkg.listed": 1}) == {"pkg.planted": 10}


def test_no_background_site_outside_allowlist():
    unlisted = _unlisted(current_table(), GRANDFATHERED)
    assert not unlisted, (
        f"raw background work outside GRANDFATHERED: {unlisted}. Durable work "
        "belongs on the job queue (pypsa_app.backend.jobs); a structural site "
        "needs a deliberate entry."
    )


def test_grandfathered_counts_are_exact():
    table = current_table()
    drift = {
        m: (n, table.get(m, 0))
        for m, n in GRANDFATHERED.items()
        if table.get(m, 0) != n
    }
    assert not drift, f"(pinned, actual) per module; the table only shrinks: {drift}"


if __name__ == "__main__":
    for module, n in sorted(current_table().items()):
        sys.stdout.write(f'    "{module}": {n},\n')
