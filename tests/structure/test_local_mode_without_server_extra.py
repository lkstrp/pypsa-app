"""Local mode starts without the packages of the `server` extra.

Stubs on `PYTHONPATH` block them in child processes too, and the app is started
rather than imported, as some parts load only at startup.
"""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import httpx
import pytest
from packaging.requirements import Requirement

from tests.structure.walker import REPO_ROOT
from tests.support.procs import LocalApps
from tests.support.waiting import wait_for

# Distribution of the extra -> the packages it makes importable.
SERVER_EXTRA = {
    "psycopg2-binary": ("psycopg2",),
    "sentry-sdk": ("sentry_sdk",),
    "boto3": ("boto3", "botocore", "s3transfer"),
    "microsandbox": ("microsandbox", "microsandbox_core"),
}


@pytest.fixture
def blocked_env(tmp_path: Path) -> dict[str, str]:
    """A bare environment in which no package of the extra can be imported."""
    stubs = tmp_path / "stubs"
    for name in (name for names in SERVER_EXTRA.values() for name in names):
        (stubs / name).mkdir(parents=True)
        message = f"No module named {name!r}"
        (stubs / name / "__init__.py").write_text(
            f"raise ModuleNotFoundError({message!r}, name={name!r})\n"
        )
    # Without LD_LIBRARY_PATH duckdb finds no libstdc++ on some machines.
    kept = ("PATH", "HOME", "LD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in kept if key in os.environ}
    return env | {"PYTHONPATH": str(stubs)}


class _BlockedApps(LocalApps):
    def __init__(self, root: Path, env: dict[str, str]) -> None:
        super().__init__(root)
        self._env = env

    def env(self) -> dict[str, str]:
        return self._env | {"HOME": str(self.root / "home")}


# Shares the one port of PYTEST_APP_PORT with the other tests that start an app.
@pytest.mark.xdist_group("two-apps")
def test_local_mode_starts_without_the_server_extra(
    tmp_path: Path, blocked_env: dict[str, str]
) -> None:
    apps = _BlockedApps(tmp_path, blocked_env)
    project = tmp_path / "project"
    project.mkdir()
    proc = apps.start("--data-dir", str(apps.data), "--yes", "--no-browser", "project")
    answer = "no answer"

    def healthy() -> dict[str, str] | None:
        nonlocal answer
        assert proc.poll() is None, apps.output(proc)
        try:
            response = httpx.get(
                f"{apps.url}health",
                headers={"Accept": "application/json"},
                timeout=5,
                trust_env=False,
            )
        except httpx.TransportError:
            return None
        answer = response.text
        report = response.json()
        return report if report["status"] == "healthy" else None

    try:
        report = wait_for(
            healthy, timeout=60, message=lambda: f"{answer}\n{apps.output(proc)}"
        )
        assert report["mode"] == "local"
        # Stopped before reading, so that the output is complete.
        proc.terminate()
        apps.finished(proc, timeout=30)
        assert "ModuleNotFoundError" not in apps.output(proc), apps.output(proc)
    finally:
        apps.close()


def test_the_worker_imports_without_the_server_extra(
    tmp_path: Path, blocked_env: dict[str, str]
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import pypsa_app.worker.__main__"],
        cwd=tmp_path,
        env=blocked_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-4000:]


def test_every_package_of_the_server_extra_is_blocked() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))
    extra = pyproject["project"]["optional-dependencies"]["server"]
    assert {Requirement(line).name for line in extra} == set(SERVER_EXTRA)
