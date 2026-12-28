"""Tests for the `pypsa-app` CLI: `serve` by default, plus the `manage` group.

All tests patch uvicorn and the registration services and check what was decided, not
that a server ran. The occupied-port test instead spawns a real subprocess, to confirm
uvicorn's bind failure actually exits the process.
"""

import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import RuntimeSetting
from pypsa_app.backend.services.projects.local import (
    open_network_file as real_open_network_file,
)
from pypsa_app.backend.settings import (
    Settings,
    env_var,
    out_of_scope_fields,
    settings,
)
from pypsa_app.cli import SOURCE_ROOT, _redact_url, main
from tests.support import s3
from tests.support.git import mark_checkout
from tests.support.katalog import write_run
from tests.support.settings import BUCKET_ENV, settings_override


@pytest.fixture(autouse=True)
def _isolate_env():
    """Fully restore os.environ, since the command writes to it directly."""
    saved = dict(os.environ)
    for key in (
        "PYPSA_APP_ENV_FILE",
        "PYPSA_APP_MODE",
        "PYPSA_APP_APP_BIND_HOST",
        "PYPSA_APP_APP_PORT",
        *(env_var(f) for f in out_of_scope_fields("local")),
    ):
        os.environ.pop(key, None)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def cli(tmp_path: Path):
    """Invoke the CLI with its outside edges patched.

    Patches at source modules since the command imports them lazily, and overrides
    `data_dir` through `settings_override`. Yields `invoke(*args, exit_code=0)`, a
    namespace of the mocks plus the click result.
    """
    settings_override(app={"data_dir": str(tmp_path / "cli-data")})
    with (
        patch("pypsa_app.cli.uvicorn.run") as uvicorn_run,
        patch("pypsa_app.cli.threading.Thread") as thread,
        patch("pypsa_app.backend.migrations.run_migrations") as run_migrations,
        patch("pypsa_app.backend.migrations.verify_schema") as verify_schema,
        patch("pypsa_app.backend.database.new_session", MagicMock()),
        patch("pypsa_app.backend.auth.authenticate.ensure_system_user"),
        patch(
            "pypsa_app.backend.services.projects.local.register_project_dir"
        ) as register_dir,
        patch(
            "pypsa_app.backend.services.projects.local.open_network_file"
        ) as register_nc,
    ):
        register_dir.return_value = SimpleNamespace(name="proj")
        register_nc.return_value = SimpleNamespace(name="net")
        calls = SimpleNamespace(
            uvicorn=uvicorn_run,
            thread=thread,
            migrations=run_migrations,
            verify=verify_schema,
            project=register_dir,
            network=register_nc,
            result=None,
        )

        def invoke(*args, exit_code=0):
            result = CliRunner().invoke(main, [str(a) for a in args])
            assert result.exit_code == exit_code, result.output or result.exception
            calls.result = result
            return calls

        invoke.calls = calls
        yield invoke


def browser_url(calls):
    """The URL the command scheduled a browser for, or None if it scheduled none."""
    if not calls.thread.call_args_list:
        return None
    kwargs = calls.thread.call_args.kwargs
    assert kwargs["target"].__name__ == "_open_when_ready"
    assert kwargs["daemon"] is True
    assert calls.thread.return_value.start.called
    return kwargs["args"][0]


# --- serving ---------------------------------------------------------------


@pytest.mark.parametrize("mode_env", [None, "local"], ids=["default", "mode-env"])
def test_bare_invocation_serves_and_opens_browser_in_local(cli, mode_env):
    if mode_env:
        os.environ["PYPSA_APP_MODE"] = mode_env
    calls = cli()
    assert calls.uvicorn.call_args.args[0] == "pypsa_app.backend.main:create_app"
    assert calls.uvicorn.call_args.kwargs["factory"] is True
    assert calls.uvicorn.call_args.kwargs["host"] == "127.0.0.1"
    assert calls.uvicorn.call_args.kwargs["port"] == 8000
    assert browser_url(calls) == "http://127.0.0.1:8000/"


def test_server_mode_binds_all_interfaces_and_opens_no_browser(cli):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert browser_url(calls) is None


def test_no_browser_flag_suppresses_the_browser(cli):
    calls = cli("--no-browser")
    assert calls.uvicorn.called
    assert browser_url(calls) is None


@pytest.mark.parametrize(
    ("args", "expected"),
    [((), "127.0.0.1"), (("--host", "192.0.2.10", "--unsafe-network"), "192.0.2.10")],
)
def test_local_mode_hands_the_bind_host_to_the_app(cli, args, expected):
    calls = cli(*args, "--no-browser")
    assert os.environ["PYPSA_APP_APP_BIND_HOST"] == expected
    assert calls.uvicorn.call_args.kwargs["host"] == expected


def test_serve_exports_the_port_as_app_port(cli):
    cli("--port", 9100, "--no-browser")
    assert os.environ["PYPSA_APP_APP_PORT"] == "9100"


def test_explicit_host_wins_over_server_mode_and_is_not_handed_to_the_app(cli):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    calls = cli("--host", "192.0.2.10")
    assert calls.uvicorn.call_args.kwargs["host"] == "192.0.2.10"
    assert "PYPSA_APP_APP_BIND_HOST" not in os.environ


NON_LOOPBACK = ["0.0.0.0", "::", "192.0.2.10"]


@pytest.mark.parametrize("host", NON_LOOPBACK)
def test_local_non_loopback_bind_is_refused_without_the_flag(cli, host, tmp_path):
    workdir = tmp_path / "checkout"
    mark_checkout(workdir)
    calls = cli(workdir, "--host", host, exit_code=2)
    assert "--unsafe-network" in calls.result.stderr
    assert "server mode" in calls.result.stderr
    assert not calls.project.called
    assert not calls.migrations.called
    assert not calls.uvicorn.called


@pytest.mark.parametrize("host", NON_LOOPBACK)
def test_local_non_loopback_bind_with_the_flag_serves_and_warns(cli, host):
    calls = cli("--host", host, "--unsafe-network")
    assert "administrator's access" in calls.result.stderr
    assert "Host check does not stop them" in calls.result.stderr
    assert calls.uvicorn.call_args.kwargs["host"] == host


@pytest.mark.parametrize("wildcard", ["0.0.0.0", "::"])
def test_local_wildcard_bind_opens_localhost(cli, wildcard):
    calls = cli("--host", wildcard, "--unsafe-network")
    assert browser_url(calls) == "http://localhost:8000/"
    assert "App: http://localhost:8000/" in calls.result.stdout


@pytest.mark.parametrize(
    "host", ["localhost", "LocalHost", "127.0.0.1", "127.0.0.2", "::1", "[::1]"]
)
def test_local_loopback_bind_needs_no_flag(cli, host):
    calls = cli("--host", host, "--no-browser")
    assert calls.uvicorn.call_args.kwargs["host"] == host
    assert "administrator" not in calls.result.stderr


@pytest.mark.parametrize("host", ["", "0", "example.test"], ids=["empty", "0", "name"])
def test_local_unrecognised_host_counts_as_non_loopback(cli, host):
    calls = cli("--host", host, exit_code=2)
    assert not calls.uvicorn.called


def test_server_mode_binds_a_wildcard_without_the_flag(cli):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    calls = cli("--host", "0.0.0.0")
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert "administrator" not in calls.result.stderr


def test_port_and_reload_reach_uvicorn(cli):
    calls = cli("--port", 9100, "--reload", "--no-browser")
    assert calls.uvicorn.call_args.kwargs["port"] == 9100
    assert calls.uvicorn.call_args.kwargs["reload"] is True
    assert calls.uvicorn.call_args.kwargs["reload_dirs"] == [str(SOURCE_ROOT)]


def test_top_port_with_an_explicit_file_host_port_reaches_uvicorn(cli):
    os.environ["PYPSA_APP_STORE_FILE_HOST_PORT"] = "65000"
    calls = cli("--port", 65535, "--no-browser")
    assert calls.uvicorn.call_args.kwargs["port"] == 65535


@pytest.mark.parametrize("port", [70000, -1, 0])
def test_out_of_range_port_is_a_usage_error(cli, port):
    calls = cli("--port", port, "--no-browser", exit_code=2)
    assert "1<=x<=65535" in calls.result.output
    assert not calls.uvicorn.called
    assert not calls.migrations.called


def test_top_port_without_room_for_the_file_host_port_is_refused(cli):
    calls = cli("--port", 65535, "--no-browser", exit_code=1)
    assert "derived PYPSA_APP_STORE_FILE_HOST_PORT" in calls.result.output
    assert not calls.uvicorn.called
    assert not calls.migrations.called


def test_data_dir_flag_reaches_the_booted_settings(cli, tmp_path: Path):
    """The flag's env write is read back by a settings build, not just set."""
    cli("--data-dir", tmp_path, "--no-browser")
    assert os.environ["PYPSA_APP_APP_DATA_DIR"] == str(tmp_path)
    assert Settings().app.data_dir == str(tmp_path)


def test_sets_no_server_only_env_vars_in_local(cli, tmp_path: Path):
    """The command must not export a var that local mode rejects."""
    cli("--port", 9000, "--data-dir", tmp_path, "--no-browser")
    leaked = {env_var(f) for f in out_of_scope_fields("local")} & set(os.environ)
    assert not leaked

    # The documented startup path must actually construct without raising.
    Settings()


def test_serve_subcommand_reaches_uvicorn_like_the_bare_form(cli):
    calls = cli("serve", "--port", 9100, "--no-browser")
    assert calls.uvicorn.call_args.args[0] == "pypsa_app.backend.main:create_app"
    assert calls.uvicorn.call_args.kwargs["port"] == 9100


def test_reload_without_subcommand_routes_to_serve(cli):
    calls = cli("--reload", "--no-browser")
    assert calls.uvicorn.call_args.kwargs["reload"] is True


def test_help_lists_serve_and_manage():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "serve" in result.output
    assert "manage" in result.output


# --- --info / --version ----------------------------------------------------


def test_info_prints_version_and_exits_without_serving(cli):
    calls = cli("--info")
    assert "Version:" in calls.result.output
    assert "PYPSA_APP_APP_DATA_DIR" in calls.result.output
    assert "PYPSA_APP_INFRA_DATABASE_URL" in calls.result.output
    assert "PYPSA_APP_INFRA_REDIS_URL: (not set)" in calls.result.output
    assert not calls.uvicorn.called


def test_database_password_is_masked_in_banner_and_info(cli):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    os.environ["PYPSA_APP_INFRA_DATABASE_URL"] = "postgresql://u:secret@h/db"
    for args in (["--no-browser"], ["--info"]):
        output = cli(*args).result.output
        assert "secret" not in output
        assert "postgresql://u:***@h/db" in output


def test_redis_password_is_masked_in_info(cli):
    os.environ["PYPSA_APP_INFRA_REDIS_URL"] = "redis://:pw@r:6379/0"
    output = cli("--info").result.output
    assert "redis://:***@r:6379/0" in output
    assert ":pw@" not in output


def test_banner_shows_derived_sqlite_url_in_local(
    cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("PYPSA_APP_INFRA_DATABASE_URL", raising=False)
    output = cli("--data-dir", tmp_path, "--no-browser").result.output
    assert f"sqlite:///{tmp_path.resolve()}/pypsa-app.db" in output
    assert "Not configured" not in output


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("postgresql://u:secret@h/db", "postgresql://u:***@h/db"),
        ("redis://:pw@r:6379/0", "redis://:***@r:6379/0"),
        ("postgresql://u@h/db", "postgresql://u@h/db"),
        ("sqlite:////data/pypsa-app.db", "sqlite:////data/pypsa-app.db"),
        ("(not set)", "(not set)"),
        (
            "postgresql://u:p@ss@Db.Example:5432/x?sslmode=require",
            "postgresql://u:***@Db.Example:5432/x?sslmode=require",
        ),
    ],
    ids=["user-password", "empty-user", "no-password", "sqlite", "not-set", "query"],
)
def test_redact_url(value: str, expected: str):
    assert _redact_url(value) == expected


def test_version_exits_without_serving(cli):
    calls = cli("--version")
    assert not calls.uvicorn.called


# --- TARGET registration ---------------------------------------------------


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_directory_target_registers_a_project_then_serves(
    cli, tmp_path: Path, *, relative: bool
):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    with CliRunner().isolated_filesystem(temp_dir=tmp_path) as cwd:
        target = Path(os.path.relpath(workdir, cwd)) if relative else workdir
        calls = cli(target, "--no-browser")

    assert calls.migrations.called
    registered = calls.project.call_args.args[1]
    assert registered.is_absolute()
    assert registered == workdir.resolve()
    assert not calls.network.called
    assert calls.uvicorn.called


def _migrate_verify_order(calls) -> MagicMock:
    """A parent mock recording the migrate and verify calls in one ordered list."""
    parent = MagicMock()
    parent.attach_mock(calls.migrations, "migrate")
    parent.attach_mock(calls.verify, "verify")
    return parent


def test_register_creates_data_dir_then_migrates_then_verifies(cli, tmp_path: Path):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    order = _migrate_verify_order(cli.calls)
    dir_at_migrate: list[bool] = []
    cli.calls.migrations.side_effect = lambda: dir_at_migrate.append(
        settings.data_dir_path.is_dir()
    )

    cli(workdir, "--no-browser")

    assert [name for name, *_ in order.mock_calls] == ["migrate", "verify"]
    assert dir_at_migrate == [True]


def test_nc_target_opens_a_project_then_serves(cli, tmp_path: Path):
    netcdf = tmp_path / "study.nc"
    netcdf.write_bytes(b"the service that reads this is stubbed out")
    calls = cli(netcdf, "--no-browser")

    assert calls.migrations.called
    assert calls.network.call_args.args[1] == netcdf
    assert not calls.project.called
    assert calls.uvicorn.called


@pytest.mark.parametrize("exists", [True, False], ids=["unusable-kind", "nonexistent"])
def test_unusable_target_is_a_usage_error(cli, tmp_path: Path, *, exists: bool):
    target = tmp_path / ("notes.txt" if exists else "nope")
    if exists:
        target.write_text("hello")
    calls = cli(target, exit_code=2)
    assert not calls.network.called
    assert not calls.project.called
    assert not calls.uvicorn.called


def test_nonexistent_nc_target_reports_the_services_refusal(cli, tmp_path: Path):
    """A missing `.nc` is the service's refusal to relay, not a usage error.

    Uses the real `open_network_file`, whose path validation fires before it
    touches the session, so the stubbed session stays untouched.
    """
    with patch(
        "pypsa_app.backend.services.projects.local.open_network_file",
        real_open_network_file,
    ):
        calls = cli(tmp_path / "gone.nc", exit_code=1)
    assert "not found" in calls.result.output.lower()
    assert not calls.uvicorn.called


@pytest.fixture
def server_mode(request, cli):
    """Server mode from the environment or from an env file, per `request.param`."""
    if request.param == "env":
        os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    else:
        request.getfixturevalue("dotenv_server")


@pytest.mark.parametrize("server_mode", ["env", "dotenv"], indirect=True)
def test_target_in_server_mode_is_a_usage_error(cli, server_mode, tmp_path: Path):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    calls = cli(workdir, exit_code=2)
    assert not calls.project.called
    assert not calls.migrations.called
    assert not calls.uvicorn.called


def _server_env_file(path: Path) -> Path:
    path.write_text(
        "PYPSA_APP_MODE=server\n" + "".join(f"{k}={v}\n" for k, v in BUCKET_ENV.items())
    )
    return path


@pytest.fixture
def cwd(tmp_path: Path):
    with CliRunner().isolated_filesystem(temp_dir=tmp_path) as path:
        yield Path(path)


@pytest.fixture
def dotenv_server(cwd: Path):
    """A named env file in the cwd that sets server mode."""
    os.environ["PYPSA_APP_ENV_FILE"] = str(_server_env_file(cwd / "server.env"))


def test_mode_from_an_env_file_binds_all_interfaces_and_opens_no_browser(
    cli, dotenv_server
):
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert not calls.thread.called


def test_a_dotenv_in_the_working_directory_is_not_read(cli, cwd: Path):
    _server_env_file(cwd / ".env")
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "127.0.0.1"
    assert calls.thread.called


@pytest.mark.parametrize("via", ["flag", "variable"])
def test_a_named_env_file_is_read_and_exported_as_absolute(cli, cwd: Path, via):
    _server_env_file(cwd / "server.env")
    args = ["--env-file", "server.env"] if via == "flag" else []
    if via == "variable":
        os.environ["PYPSA_APP_ENV_FILE"] = "server.env"
    calls = cli(*args)
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert os.environ["PYPSA_APP_ENV_FILE"] == str(cwd / "server.env")


@pytest.mark.parametrize("command", [(), ("manage", "settings", "list")])
@pytest.mark.parametrize("via", ["flag", "variable"])
@pytest.mark.parametrize("name", ["missing.env", "a-directory", "a-pipe"])
def test_an_unreadable_env_file_is_a_usage_error(cli, cwd: Path, command, via, name):
    (cwd / "a-directory").mkdir()
    os.mkfifo(cwd / "a-pipe")
    if via == "variable":
        os.environ["PYPSA_APP_ENV_FILE"] = name
        args = command
    elif command:
        args = ("manage", "--env-file", name, *command[1:])
    else:
        args = ("--env-file", name)
    calls = cli(*args, exit_code=2)
    assert name in calls.result.output
    assert not calls.migrations.called
    assert not calls.uvicorn.called


def test_invalid_setting_fails_before_serving(cli):
    os.environ["PYPSA_APP_RUNS_WORKER_KINDS"] = "bogus"
    calls = cli("--no-browser", exit_code=1)
    assert "PYPSA_APP_RUNS_WORKER_KINDS" in calls.result.output
    assert not calls.uvicorn.called


def test_project_registration_error_reports_and_does_not_serve(cli, tmp_path: Path):
    workdir = tmp_path / "study"
    workdir.mkdir()

    def boom(*_args, **_kwargs):
        raise UnprocessableError(f"not a git repository: {workdir}")

    with patch("pypsa_app.backend.services.projects.local.register_project_dir", boom):
        calls = cli(workdir, exit_code=1)
    assert "not a git repository" in calls.result.output
    assert not calls.uvicorn.called


# --- manage ---------------------------------------------------------------


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """An isolated sqlite database the CLI's own migration step creates."""
    url = f"sqlite:///{tmp_path}/pypsa-app.db"
    settings_override(
        mode="server", infra={"database_url": url}, app={"data_dir": str(tmp_path)}
    )
    return url


def _invoke(*args: str):
    return CliRunner().invoke(main, ["manage", *args])


def test_manage_without_subcommand_lists_settings_not_password_commands():
    result = CliRunner().invoke(main, ["manage"])

    assert "settings" in result.output
    assert "enable-password-login" not in result.output
    assert "disable-password-login" not in result.output


def test_manage_migrates_then_verifies(cli, db_url: str):
    order = _migrate_verify_order(cli.calls)

    cli("manage", "settings", "list")

    assert [name for name, *_ in order.mock_calls] == ["migrate", "verify"]


def test_manage_settings_get_shows_a_value_from_the_env_file(tmp_path: Path) -> None:
    """A subprocess, as this process's settings are built before the CLI runs."""
    env_file = tmp_path / "named.env"
    env_file.write_text("PYPSA_APP_AGENT_EXEC_TIMEOUT=77\n")
    argv = ["manage", "--env-file", str(env_file), "settings", "get"]
    proc = subprocess.run(
        [sys.executable, "-m", "pypsa_app.cli", *argv, "agent.exec_timeout"],
        env={
            **os.environ,
            "PYPSA_APP_MODE": "local",
            "PYPSA_APP_APP_DATA_DIR": str(tmp_path / "data"),
        },
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "value: 77" in proc.stdout


def test_manage_creates_a_missing_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "missing" / "data"
    settings_override(
        mode="server",
        infra={"database_url": f"sqlite:///{tmp_path}/pypsa-app.db"},
        app={"data_dir": str(data_dir)},
    )

    result = _invoke("settings", "list")

    assert result.exit_code == 0, result.output or result.exception
    assert data_dir.is_dir()


def test_settings_set_then_get_shows_override_then_unset_restores_default(
    db_url: str,
) -> None:
    result = _invoke("settings", "set", "auth.session_ttl", "7200")
    assert result.exit_code == 0, result.output
    assert "7200" in result.output

    got = _invoke("settings", "get", "auth.session_ttl")
    assert got.exit_code == 0, got.output
    assert "source: override" in got.output
    assert "class: live" in got.output
    assert "value: 7200" in got.output

    assert _invoke("settings", "unset", "auth.session_ttl").exit_code == 0
    assert "source: default" in _invoke("settings", "get", "auth.session_ttl").output


def test_settings_unset_refuses_an_unknown_name(db_url: str) -> None:
    result = _invoke("settings", "unset", "store_upstream")

    assert result.exit_code != 0
    assert "store_upstream: unknown setting" in result.output


def test_settings_unset_drops_a_row_under_an_old_flat_key(db_url: str) -> None:
    assert _invoke("settings", "list").exit_code == 0  # migrates the database
    engine = create_engine(db_url)
    with Session(engine) as db:
        db.add(RuntimeSetting(key="run_sync_interval", value="3"))
        db.commit()

    result = _invoke("settings", "unset", "run_sync_interval")

    assert result.exit_code == 0, result.output
    assert "run_sync_interval: unset" in result.output
    with Session(engine) as db:
        assert db.query(RuntimeSetting).count() == 0
    engine.dispose()


def test_settings_unset_repairs_a_row_that_refuses_boot(db_url: str) -> None:
    assert _invoke("settings", "list").exit_code == 0  # migrates the database
    engine = create_engine(db_url)
    with Session(engine) as db:
        db.add(RuntimeSetting(key="auth.registration_approval", value="{not json"))
        db.commit()
    settings_override(store={"file_host_url": "https://files.example.org"})

    refused = _invoke("reindex")
    assert refused.exit_code != 0
    assert "manage settings unset auth.registration_approval" in refused.output

    result = _invoke("settings", "unset", "auth.registration_approval")

    assert result.exit_code == 0, result.output
    with Session(engine) as db:
        assert db.query(RuntimeSetting).count() == 0
    engine.dispose()


def test_settings_list_has_one_line_per_field(db_url: str) -> None:
    result = _invoke("settings", "list")

    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.startswith("mode ")]
    assert len(lines) == 1
    assert "boot" in lines[0]


def test_settings_list_marks_pinned_fields(db_url: str) -> None:
    settings_override(auth={"session_ttl": 100})

    result = _invoke("settings", "list")

    line = next(
        ln for ln in result.output.splitlines() if ln.startswith("auth.session_ttl ")
    )
    assert "(pinned by the environment)" in line


def test_settings_set_on_a_pinned_field_is_refused(db_url: str) -> None:
    settings_override(auth={"session_ttl": 100})

    result = _invoke("settings", "set", "auth.session_ttl", "50")

    assert result.exit_code == 1
    assert (
        "auth.session_ttl: pinned by the environment (PYPSA_APP_AUTH_SESSION_TTL)"
        in result.output
    )


def test_settings_set_on_a_boot_field_is_refused(db_url: str) -> None:
    result = _invoke("settings", "set", "mode", "local")

    assert result.exit_code == 1
    assert "mode: " in result.output


def test_settings_set_on_a_restart_field_says_so(db_url: str) -> None:
    result = _invoke("settings", "set", "app.cors_origins", "http://x")

    assert result.exit_code == 0, result.output
    assert "applies after a restart" in result.output


def test_settings_set_parses_json_for_non_text_fields(db_url: str) -> None:
    result = _invoke("settings", "set", "auth.oidc_only", "false")

    assert result.exit_code == 0, result.output


def test_settings_set_keeps_text_fields_as_is(db_url: str) -> None:
    result = _invoke("settings", "set", "agent.llm_base_url", "123")

    assert result.exit_code == 0, result.output
    assert "123" in _invoke("settings", "get", "agent.llm_base_url").output


def test_settings_set_and_get_mask_a_secret(db_url: str) -> None:
    result = _invoke("settings", "set", "agent.llm_api_key", "sk-very-secret")

    assert result.exit_code == 0, result.output
    assert "sk-very-secret" not in result.output
    got = _invoke("settings", "get", "agent.llm_api_key")
    assert "sk-very-secret" not in got.output
    assert "value: '***'" in got.output
    assert "sk-very-secret" not in _invoke("settings", "list").output


def test_settings_list_masks_the_password_in_a_url(tmp_path: Path) -> None:
    settings_override(
        mode="server",
        infra={"database_url": f"sqlite:///{tmp_path}/pypsa-app.db"},
        agent={"llm_base_url": "http://user:hunter2@localhost:8080/v1"},
        app={"data_dir": str(tmp_path)},
    )

    result = _invoke("settings", "list")

    assert result.exit_code == 0, result.output
    assert "hunter2" not in result.output
    assert "user:***@localhost" in result.output


# --- fail-fast on an occupied port ----------------------------------------


def test_occupied_port_exits_nonzero(tmp_path: Path):
    """No guard of our own, uvicorn's bind failure must end the process."""
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        port = occupied.getsockname()[1]

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pypsa_app.cli",
                "--no-browser",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env={
                **os.environ,
                "PYPSA_APP_MODE": "local",
                "PYPSA_APP_APP_DATA_DIR": str(tmp_path / "data"),
            },
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "address already in use" in (proc.stdout + proc.stderr).lower()


KATALOG_ENV = (
    "KATALOG_S3_ENDPOINT",
    "KATALOG_S3_BUCKET",
    "KATALOG_S3_REGION",
    "KATALOG_S3_ACCESS_KEY_ID",
    "KATALOG_S3_SECRET_ACCESS_KEY",
)


@pytest.fixture
def katalog_bucket(monkeypatch: pytest.MonkeyPatch):
    """The bucket the `katalog` commands reach through their environment."""
    with s3.store_bucket("katalog") as bucket:
        store = s3.settings_for(bucket)["store"]
        values = (
            # moto answers on AWS's own address.
            store["bucket_endpoint"] or "https://s3.amazonaws.com",
            bucket.name,
            store["bucket_region"],
            store["bucket_access_key_id"],
            store["bucket_secret_access_key"],
        )
        for name, value in zip(KATALOG_ENV, values, strict=True):
            monkeypatch.setenv(name, value)
        yield bucket


def _katalog(*args: object, exit_code: int = 0) -> str:
    result = CliRunner().invoke(main, ["katalog", *map(str, args)])
    assert result.exit_code == exit_code, result.output
    return result.output


@pytest.mark.parametrize("command", [["clean"], ["withdraw", "a", "--reason", "r"]])
def test_katalog_names_every_missing_variable(
    command: list[str], monkeypatch: pytest.MonkeyPatch
):
    for name in KATALOG_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KATALOG_S3_BUCKET", "b")

    output = _katalog(*command, exit_code=1)

    assert all(name in output for name in KATALOG_ENV if name != "KATALOG_S3_BUCKET")
    assert "KATALOG_S3_BUCKET" not in output


def test_katalog_publishes_withdraws_and_cleans(katalog_bucket, tmp_path: Path):
    entry = write_run(tmp_path, "alpha")
    network = tmp_path / "alpha" / "networks" / "solved_2030.nc"
    size = network.stat().st_size

    output = _katalog("publish", entry, "--files", tmp_path, "--dry-run")
    assert f"({size} bytes)" in output
    assert "nothing changed" in output
    assert katalog_bucket.list_objects("") == []

    _katalog("publish", entry, "--files", tmp_path)
    assert katalog_bucket.get_bytes("index.json")

    assert "needs a higher version" in _katalog(
        "publish",
        write_run(tmp_path, "alpha", title="New"),
        "--files",
        tmp_path,
        exit_code=1,
    )
    assert "withdrawn alpha v1" in _katalog("withdraw", "alpha", "--reason", "bad")
    katalog_bucket.put_bytes("objects/" + "f" * 64, b"orphan")
    _katalog("clean")
    assert katalog_bucket.get_bytes("objects/" + "f" * 64), "not yet 30 days old"


def test_katalog_reports_a_bucket_that_refuses(
    katalog_bucket, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("KATALOG_S3_BUCKET", "nowhere")

    assert "bucket" in _katalog("clean", exit_code=1)


def test_katalog_reports_invalid_bucket_settings(
    katalog_bucket, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("KATALOG_S3_ENDPOINT", "not a url")

    assert "invalid bucket settings" in _katalog("clean", exit_code=1)


def test_katalog_files_prints_the_entry_block(tmp_path: Path):
    write_run(tmp_path, "alpha")

    output = _katalog("files", tmp_path / "alpha")

    assert "path: networks/solved_2030.nc" in output
