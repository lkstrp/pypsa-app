"""The KINDS table is the one place a job kind is described."""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys

import pytest

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.nudge import MemoryJobNudge
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.settings import JOB_KINDS, WORKER_KIND_NAMES, settings
from pypsa_app.worker import host
from pypsa_app.worker.jobs import (
    INLOOP_KINDS,
    KINDS,
    Runtime,
    child_entry,
    runners,
)
from tests.structure.walker import SRC_ROOT, calls_named, parse
from tests.support.settings import settings_override


def test_kinds_cover_the_job_kinds_and_leases() -> None:
    assert set(KINDS) == set(JOB_KINDS) == set(queue.LEASE)


def test_each_kind_has_one_runner_and_a_known_capacity() -> None:
    for kind, entry in KINDS.items():
        assert (entry.child is None) != (entry.inloop is None), kind
        assert entry.carrier in WORKER_KIND_NAMES, kind


def test_each_kind_names_its_entry() -> None:
    for kind, described in KINDS.items():
        module = importlib.import_module(
            f"pypsa_app.worker.jobs.{described.child or described.inloop}"
        )
        assert callable(module.entry), kind
        if described.child is not None:
            assert child_entry(kind) is module.entry


def test_runners_are_the_inloop_kinds() -> None:
    runtime = Runtime(log=MemorySessionLog(), exec=None)
    assert runners(runtime).keys() == INLOOP_KINDS


def _imports_build_worker_from_host(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "pypsa_app.worker.host"
        and any(alias.name == "build_worker" for alias in node.names)
        for node in ast.walk(tree)
    )


@pytest.mark.parametrize(
    "module_name", ["pypsa_app.backend.boot", "pypsa_app.worker.__main__"]
)
def test_only_the_host_builds_a_worker(module_name: str) -> None:
    tree = parse(SRC_ROOT / f"{module_name.replace('.', '/')}.py")
    assert calls_named(tree, "Worker") == []
    assert _imports_build_worker_from_host(tree)


def test_build_worker_serves_the_task_and_io_capacity_kinds() -> None:
    settings_override(runs={"worker_kinds": "task,io"})
    worker = host.build_worker(
        Runtime(log=MemorySessionLog(), exec=None), nudge=MemoryJobNudge()
    )
    assert worker.kinds == {
        "settle",
        "reconcile",
        "publish",
        "proposal",
        "stop",
        "meter",
        "email",
        "archive_log",
    }
    assert worker.capped == {"task", "io"}


def test_importing_the_child_leaves_the_agent_stack_unloaded() -> None:
    code = (
        "import sys, pypsa_app.worker.child\n"
        "bad = [m for m in ('pydantic_ai', 'pypsa_app.backend.agent.turn_job')"
        " if m in sys.modules]\n"
        "sys.exit(','.join(bad) if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_build_worker_hands_its_factory_its_configuration() -> None:
    settings_override(runs={"worker_kinds": "task,io"})
    nudge = MemoryJobNudge()
    seen: list[dict[str, object]] = []

    def spy(**kwargs: object) -> object:
        seen.append(kwargs)
        return object()

    host.build_worker(
        Runtime(log=MemorySessionLog(), exec=None), nudge=nudge, factory=spy
    )

    (kwargs,) = seen
    assert kwargs["kinds"] == frozenset({"task", "io"})
    assert kwargs["caps"] == settings.worker_caps
    assert kwargs["tick_interval"] == settings.runs.sync_interval
    assert kwargs["reconcile"] == settings.runs_enabled
    assert kwargs["nudge"] is nudge
