"""`build_local_exec`: the one `LocalExec` the app builds from its settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.services.runs.compute.local import build_local_exec
from pypsa_app.backend.settings import Settings, install_overrides
from runner.calls._budget import BudgetedExecutor, TurnBudget
from runner.calls._call import Call, collect
from runner.calls._envstore import DisabledEnvs
from runner.calls._executor import LocalExecutor
from runner.calls._locks import WorkdirLocks
from runner.calls._runtime import CallSurface
from tests.support.agent import EXEC_CONFIG, make_turn

if TYPE_CHECKING:
    from pathlib import Path


def test_env_drops_app_prefix_and_secret_suffixes() -> None:
    settings = install_overrides(mode="local")
    environ = {
        "PYPSA_APP_AGENT_LLM_API_KEY": "k",
        "PYPSA_APP_INFRA_DATABASE_URL": "u",
        "PYPSA_APP_APP_DATA_DIR": "d",
        "PYPSA_APP_MODE": "local",
        "PYPSA_APP_RUNS_PIXI_PATH": "p",
        "pypsa_app_x": "x",
        "MY_KEY": "1",
        "MY_SECRET": "2",
        "MY_TOKEN": "3",
        "MY_PASSWORD": "4",
        "PATH": "/bin",
        "HOME": "/home/x",
        "HTTPS_PROXY": "http://proxy:3128",
    }

    env = build_local_exec(settings, environ).env

    assert dict(env) == {
        "PATH": "/bin",
        "HOME": "/home/x",
        "HTTPS_PROXY": "http://proxy:3128",
    }


async def test_tool_call_child_sees_no_app_variable(tmp_path: Path) -> None:
    environ = {
        "PYPSA_APP_MODE": "local",
        "PYPSA_APP_RUNS_PIXI_PATH": "p",
        "pypsa_app_x": "x",
        "PATH": "/bin",
    }
    exec_ = build_local_exec(install_overrides(mode="local"), environ)
    call = Call(argv=["/usr/bin/env"], cwd=tmp_path, timeout=30, output_cap=10_000)

    result = await collect(exec_.surface().for_turn().executor, call)

    names = {line.split("=", 1)[0] for line in result.stdout.splitlines()}
    assert "PATH" in names
    assert not {n for n in names if n.upper().startswith("PYPSA_APP_")}


def test_env_defaults_to_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYPSA_APP_AGENT_LLM_API_KEY", "k")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")

    env = build_local_exec(install_overrides(mode="local")).env

    assert "PYPSA_APP_AGENT_LLM_API_KEY" not in env
    assert env["HTTPS_PROXY"] == "http://proxy:3128"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, TurnBudget(60, 600, 1800, 262144)),
        (
            {
                "agent": {
                    "tool_call_budget": 3,
                    "exec_timeout": 4,
                    "turn_timeout": 5,
                    "exec_output_cap": 6,
                }
            },
            TurnBudget(3, 4, 5, 6),
        ),
    ],
    ids=["local-default", "explicit-overrides"],
)
def test_budget_is_the_local_default_unless_overridden(
    overrides: dict[str, object], expected: TurnBudget
) -> None:
    exec_ = build_local_exec(install_overrides(mode="local", **overrides), {})

    assert exec_.budget == expected


def test_local_mode_accepts_run_max_duration() -> None:
    settings = install_overrides(mode="local", runs={"max_duration": 120})

    assert isinstance(settings, Settings)
    assert settings.runs.max_duration == 120


def test_turn_deps_wrap_a_budgeted_surface() -> None:
    exec_ = build_local_exec(install_overrides(mode="local"), {})
    turn = make_turn(exec=EXEC_CONFIG)

    deps = turn_deps(turn, exec_.surface())

    assert deps.exec is not None
    assert isinstance(deps.exec.executor, BudgetedExecutor)


def test_turn_deps_keep_an_unbudgeted_executor() -> None:
    executor = LocalExecutor("pixi", WorkdirLocks())
    turn = make_turn(exec=EXEC_CONFIG)

    deps = turn_deps(turn, CallSurface(executor, DisabledEnvs()))

    assert deps.exec is not None
    assert deps.exec.executor is executor
