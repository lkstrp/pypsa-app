"""A server, and the Katalog commands, name the package of the extra they lack."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.support.procs import run_without
from tests.support.settings import BUCKET_ENV

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path

SERVER_ENV = {
    "PYPSA_APP_MODE": "server",
    "PYPSA_APP_INFRA_DATABASE_URL": "postgresql+psycopg2://u:p@localhost:5432/db",
    "PYPSA_APP_INFRA_REDIS_URL": "redis://localhost:6379/0",
    **BUCKET_ENV,
}


def run_cli(
    modules: tuple[str, ...], args: list[str], tmp_path: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    code = f"from pypsa_app.cli import main\nmain({args!r}, prog_name='pypsa-app')\n"
    return run_without(modules, code, tmp_path, env)


def assert_names(result: subprocess.CompletedProcess[str], *packages: str) -> None:
    output = result.stdout + result.stderr
    assert "Traceback" not in output, output
    for package in packages:
        assert package in output
    assert "uv sync --extra server" in output
    assert "pip install 'pypsa-app[server]'" in output


def test_serve_in_server_mode_names_every_missing_package(tmp_path: Path) -> None:
    result = run_cli(("psycopg2", "boto3"), ["serve"], tmp_path, SERVER_ENV)

    assert result.returncode == 1, result.stderr
    assert_names(result, "psycopg2", "boto3")


def test_reindex_names_every_missing_package(tmp_path: Path) -> None:
    result = run_cli(("psycopg2", "boto3"), ["manage", "reindex"], tmp_path, SERVER_ENV)

    assert result.returncode == 1, result.stderr
    assert_names(result, "psycopg2", "boto3")


def test_the_worker_logs_every_missing_package(tmp_path: Path) -> None:
    code = "from pypsa_app.worker.__main__ import main\nsys.exit(main())\n"

    result = run_without(("psycopg2", "boto3"), code, tmp_path, SERVER_ENV)

    assert result.returncode == 2, result.stderr
    assert_names(result, "psycopg2", "boto3")
    assert "ERROR" in result.stdout + result.stderr


@pytest.mark.parametrize(
    "code",
    [
        "from pypsa_app.cli import main\nmain(['serve'])\n",
        "from pypsa_app.cli import main\nmain(['manage', 'reindex'])\n",
        "from pypsa_app.worker.__main__ import main\nsys.exit(main())\n",
    ],
    ids=["serve", "reindex", "worker"],
)
def test_a_sentry_dsn_adds_the_sdk_to_the_missing_packages(
    code: str, tmp_path: Path
) -> None:
    env = SERVER_ENV | {"PYPSA_APP_INFRA_SENTRY_DSN": "https://key@localhost/1"}

    result = run_without(("boto3", "sentry_sdk"), code, tmp_path, env)

    assert result.returncode != 0
    assert_names(result, "boto3", "sentry-sdk")


def test_a_katalog_command_names_boto3_in_local_mode_too(tmp_path: Path) -> None:
    result = run_cli(("boto3",), ["katalog", "clean"], tmp_path, {})

    assert result.returncode == 1, result.stderr
    assert_names(result, "boto3")
