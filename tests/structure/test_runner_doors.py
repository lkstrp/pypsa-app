"""The runner's public doors declare a clean `__all__`; the rest is private."""

import importlib
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_RUNNER_SRC = _ROOT / "src" / "runner"

_DOORS = [
    "runner",
    "runner.bodylimit",
    "runner.calls",
    "runner.contentstore",
    "runner.plugin.pypsa_app_snapshot",
    "runner.sitetier",
    "runner.snakemake_args",
    "runner.pixi",
    "runner.cappedread",
    "runner.exechost.client",
]
_TOOLKIT_DOORS = [door for door in _DOORS if door != "runner"]

_KEEP = {
    "runner.plugin",
    "runner.exechost",
    "runner.exechost.__main__",
    "runner.plugin.pypsa_app_snapshot.__main__",
}
_KEEP_PACKAGES = (
    "runner.plugin.snakemake_logger_plugin_pypsa_app",
    "runner.plugin.snakemake_storage_plugin_pypsa_app",
)

_PRIVATE_MODULES = [
    "_backend",
    "_config",
    "_dirwalk",
    "_factory",
    "_local",
    "_runstate",
    "_sitesweep",
    "_transport",
    "_transports",
    "_views",
    "_vm",
    "_wrapper",
    "_events",
]


@pytest.mark.parametrize("door", _DOORS)
def test_all_is_unique_and_resolves(door):
    module = importlib.import_module(door)
    names = module.__all__
    assert names
    assert len(names) == len(set(names))
    for name in names:
        assert hasattr(module, name), name


def _dotted(path: Path) -> str:
    parts = list(path.relative_to(_RUNNER_SRC.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_private(dotted: str) -> bool:
    return any(
        part.startswith("_") and not (part.startswith("__") and part.endswith("__"))
        for part in dotted.split(".")
    )


def test_every_runner_module_is_private_or_a_door_or_kept():
    stray = []
    for path in sorted(_RUNNER_SRC.rglob("*.py")):
        dotted = _dotted(path)
        if (
            _is_private(dotted)
            or dotted in _DOORS
            or dotted in _KEEP
            or dotted.startswith(_KEEP_PACKAGES)
        ):
            continue
        stray.append(dotted)
    assert not stray


@pytest.mark.parametrize("door", _TOOLKIT_DOORS)
def test_toolkit_door_does_not_pull_the_run_compute(door):
    code = (
        "import importlib, sys\n"
        f"importlib.import_module({door!r})\n"
        f"private = {_PRIVATE_MODULES!r}\n"
        "bad = sorted(\n"
        "    m for m in sys.modules\n"
        "    if any(m == f'runner.{p}' or m.startswith(f'runner.{p}.')\n"
        "           for p in private)\n"
        ")\n"
        "sys.exit(','.join(bad) if bad else 0)\n"
    )
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]


def _contracts():
    config = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    return config["tool"]["importlinter"]["contracts"]


def test_runner_doors_contract_replaces_the_deny_list():
    contracts = _contracts()
    assert "runner-toolkit" not in {c["name"] for c in contracts}
    private = [
        c
        for c in contracts
        if c["type"] == "private_modules"
        and c["packages_with_private_modules"] == ["runner"]
    ]
    assert [c["name"] for c in private] == ["runner-doors"]
    assert not private[0].get("ignore_imports")


def test_every_contract_pins_unmatched_ignores_to_error():
    for contract in _contracts():
        assert "unmatched_ignore_imports_alerting" in contract, contract["name"]
        assert contract["unmatched_ignore_imports_alerting"] == "error", contract[
            "name"
        ]
