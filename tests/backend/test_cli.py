"""Tests for the `pypsa-app` CLI: `serve` by default, plus the `manage` group.

All tests patch uvicorn and the registration services and check what was decided, not
that a server ran. The occupied-port test instead spawns a real subprocess, to confirm
a taken port ends it.
"""

import itertools
import json
import os
import shlex
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pypsa_app.backend import local_instance
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.local_instance import (
    RunningApp,
    mint_link_code,
    read_token,
    redeem_link_code,
    write_token,
)
from pypsa_app.backend.models import Project, RuntimeSetting
from pypsa_app.backend.services.projects.local import (
    open_network_file as real_open_network_file,
)
from pypsa_app.backend.settings import (
    Settings,
    current,
    env_var,
    out_of_scope_fields,
    settings,
)
from pypsa_app.cli import (
    HANDOVER_TIMEOUT,
    SOURCE_ROOT,
    VERSION,
    _open_when_ready,
    main,
)
from tests.support import s3
from tests.support.folder_tree import folder_tree
from tests.support.git import add_worktree, mark_checkout
from tests.support.katalog import write_run
from tests.support.link_page import link_in
from tests.support.procs import app_port
from tests.support.settings import BUCKET_ENV, settings_override
from tests.support.study import local_git_repo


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
def edges():
    """The server and the browser opener, patched."""
    with (
        patch("pypsa_app.cli._run_uvicorn") as uvicorn_run,
        patch("pypsa_app.cli._bind", return_value=[]),
        patch("pypsa_app.cli.threading.Thread") as thread,
    ):
        yield uvicorn_run, thread


@pytest.fixture
def cli(tmp_path: Path, edges):
    """Invoke the CLI with its outside edges patched.

    Patches at source modules since the command imports them lazily, and overrides
    `data_dir` through `settings_override`. Yields `invoke(*args, exit_code=0)`, a
    namespace of the mocks plus the click result.
    """
    settings_override(app={"data_dir": str(tmp_path / "cli-data")})
    # The command's own settings build reads the env, and writes the token there.
    os.environ["PYPSA_APP_APP_DATA_DIR"] = str(tmp_path / "cli-data")
    uvicorn_run, thread = edges
    with (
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
        register_dir.return_value = SimpleNamespace(id="p1", name="proj")
        register_nc.return_value = SimpleNamespace(id="n1", name="net")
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


def test_local_start_writes_the_token_and_prints_its_link(cli, tmp_path: Path):
    tokens = []
    cli.calls.uvicorn.side_effect = lambda *_, **__: tokens.append(
        read_token(tmp_path / "cli-data")
    )
    calls = cli()
    [token] = tokens
    assert token
    assert (
        f"App: http://127.0.0.1:8000/projects/p1?token={token}\n" in calls.result.output
    )


def test_the_opened_page_leads_to_a_link_with_a_one_use_code(tmp_path: Path):
    token = write_token(tmp_path)
    with (
        patch("urllib.request.OpenerDirector.open") as urlopen,
        patch("webbrowser.open") as browser,
    ):
        _open_when_ready("http://127.0.0.1:8000/", tmp_path, "/projects/p1")

    assert urlopen.call_args.args[0] == "http://127.0.0.1:8000/health"
    base, code = link_in(browser.call_args.args[0]).split("?token=")
    assert base == "http://127.0.0.1:8000/projects/p1"
    assert code != token
    assert redeem_link_code(tmp_path, code)


def test_the_app_settings_built_for_the_target_already_carry_the_bind_host(cli):
    seen = []

    def register(*_args):
        seen.append(os.environ.get("PYPSA_APP_APP_BIND_HOST"))
        return SimpleNamespace(id="p1", name="proj")

    cli.calls.project.side_effect = register
    cli("--host", "192.0.2.10", "--unsafe-network", "--no-browser")

    assert seen == ["192.0.2.10"]


def test_server_mode_binds_all_interfaces_and_opens_no_browser(cli):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert browser_url(calls) is None
    assert "token=" not in calls.result.output
    assert "API docs" not in calls.result.output


def test_no_browser_flag_suppresses_the_browser(cli):
    calls = cli("--no-browser")
    assert calls.uvicorn.called
    assert "API docs: http://127.0.0.1:8000/docs" in calls.result.output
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
    assert "anyone with the link has full access" in calls.result.stderr
    assert "not encrypted" in calls.result.stderr
    assert calls.uvicorn.call_args.kwargs["host"] == host


@pytest.mark.parametrize("wildcard", ["0.0.0.0", "::"])
def test_local_wildcard_bind_opens_loopback(cli, wildcard):
    calls = cli("--host", wildcard, "--unsafe-network")
    url = (
        "http://127.0.0.1:8000/" if wildcard == "0.0.0.0" else "http://localhost:8000/"
    )
    assert browser_url(calls) == url
    assert f"App: {url}" in calls.result.stdout


@pytest.mark.parametrize(
    "host", ["localhost", "LocalHost", "127.0.0.1", "127.0.0.2", "::1", "[::1]"]
)
def test_local_loopback_bind_needs_no_flag(cli, host):
    calls = cli("--host", host, "--no-browser")
    assert calls.uvicorn.call_args.kwargs["host"] == host
    assert "anyone with the link" not in calls.result.stderr


@pytest.mark.parametrize("host", ["", "0", "example.test"], ids=["empty", "0", "name"])
def test_local_unrecognised_host_counts_as_non_loopback(cli, host):
    calls = cli("--host", host, exit_code=2)
    assert not calls.uvicorn.called


def test_server_mode_binds_a_wildcard_without_the_flag(cli):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)
    calls = cli("--host", "0.0.0.0")
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert "anyone with the link" not in calls.result.stderr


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


@pytest.mark.parametrize(
    ("name", "kind"), [("grid.h5", "HDF5"), ("grid.xlsx", "Excel")]
)
def test_a_target_in_another_format_shows_how_to_convert_it(
    start, tmp_path: Path, name, kind
):
    (tmp_path / name).write_bytes(b"x")

    run = start(name, exit_code=2)

    assert (
        f"Error: {kind} networks are not read, only .nc networks are accepted. "
        f'Convert it with: pypsa.Network("{name}").export_to_netcdf("grid.nc")'
    ) in run.output
    assert not run.served
    assert start.projects() == {}


def test_a_target_of_another_kind_names_what_is_accepted(start, tmp_path: Path):
    (tmp_path / "notes.txt").write_text("x")

    run = start("notes.txt", exit_code=2)

    assert "TARGET must be a directory or a network file (.nc): " in run.output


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


# --- start cases ----------------------------------------------------------


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edges):
    """Invoke the CLI against a real database, with no server and no browser.

    `start(*args, answer=None)` runs without a terminal unless `answer` is given.
    """
    data = tmp_path / "cli-data"
    data.mkdir()
    settings_override(mode="local", app={"data_dir": str(data)})
    os.environ["PYPSA_APP_APP_DATA_DIR"] = str(data)
    url = current().infra.database_url
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "home-link").symlink_to(home)
    monkeypatch.chdir(tmp_path)

    uvicorn_run, thread = edges

    def invoke(*args, answer: str | None = None, exit_code: int = 0):
        uvicorn_run.reset_mock()
        thread.reset_mock()
        with patch(
            "click.testing._NamedTextIOWrapper.isatty",
            return_value=answer is not None,
        ):
            result = CliRunner().invoke(main, [str(a) for a in args], input=answer)
        assert result.exit_code == exit_code, result.output or result.exception
        served = uvicorn_run.called
        page = thread.call_args.kwargs["args"][2] if thread.called else None
        return SimpleNamespace(output=result.output, served=served, page=page)

    def projects() -> dict[str, str]:
        engine = create_engine(url)
        try:
            with Session(engine) as db:
                return {
                    p.path or p.name: str(p.id) for p in db.scalars(select(Project))
                }
        finally:
            engine.dispose()

    invoke.projects = projects
    invoke.data = data
    return invoke


def _folder(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "notes.txt").write_text("x")
    return path


def _checkout(path: Path) -> Path:
    mark_checkout(_folder(path))
    return path


def _worktree(path: Path) -> Path:
    repo = local_git_repo(path.parent)
    return add_worktree(repo, path)


@pytest.mark.parametrize("make", [_checkout, _worktree], ids=["checkout", "worktree"])
def test_the_current_folder_with_git_opens_as_a_project(
    start, tmp_path: Path, monkeypatch, make
):
    folder = make(tmp_path / "study")
    monkeypatch.chdir(folder)

    first = start()
    project_id = start.projects()[str(folder)]
    again = start()

    assert first.page == again.page == f"/projects/{project_id}"
    assert start.projects() == {str(folder): project_id}
    assert "[y/N]" not in first.output + again.output


def test_a_known_plain_folder_opens_without_a_question(
    start, tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(_folder(tmp_path / "study"))
    start("--yes")

    again = start()

    assert again.page == f"/projects/{start.projects()[str(tmp_path / 'study')]}"
    assert "git" not in again.output


@pytest.mark.parametrize(
    ("args", "answer"), [((), "y\n"), (("--yes",), None), (("-y",), None)]
)
def test_a_plain_folder_opens_after_a_yes(
    start, tmp_path: Path, monkeypatch, args, answer
):
    folder = _folder(tmp_path / "study")
    monkeypatch.chdir(folder)

    run = start(*args, answer=answer)

    assert "study has no git" in run.output
    assert "Viewing networks and chat work" in run.output
    assert "runs, diffs and undo need git" in run.output
    assert "root of the git repository" not in run.output
    assert ("Open this folder as a project? [y/N]" in run.output) is (not args)
    assert run.page == f"/projects/{start.projects()[str(folder)]}"


@pytest.mark.parametrize(
    ("answer", "exit_code"),
    [("n\n", 0), ("\n", 0), ("", 1), (None, 0)],
    ids=["no", "default", "end-of-input", "no-terminal"],
)
def test_a_plain_folder_stays_unchanged_without_a_yes(
    start, tmp_path: Path, monkeypatch, answer, exit_code
):
    folder = _folder(tmp_path / "study")
    monkeypatch.chdir(folder)
    before = folder_tree(folder)

    run = start(answer=answer, exit_code=exit_code)

    assert folder_tree(folder) == before
    assert start.projects() == {}
    assert run.served is (exit_code == 0)
    assert run.page == ("/projects" if exit_code == 0 else None)
    if answer is None:
        assert f"pypsa-app {folder} --yes --data-dir {start.data}" in run.output
    else:
        assert "[y/N]" in run.output


def test_the_yes_command_carries_the_env_file(start, tmp_path: Path, monkeypatch):
    (tmp_path / "named.env").write_text("PYPSA_APP_AGENT_EXEC_TIMEOUT=77\n")
    folder = _folder(tmp_path / "study")
    monkeypatch.chdir(folder)

    run = start("--env-file", "../named.env")

    command = run.output.split("run: ")[1].splitlines()[0]
    env_file = folder / ".." / "named.env"
    assert shlex.split(command)[-2:] == ["--env-file", str(env_file)]


def test_ctrl_c_at_the_question_stops_without_writing(
    start, tmp_path: Path, monkeypatch
):
    folder = _folder(tmp_path / "study")
    monkeypatch.chdir(folder)

    with patch("click.termui.visible_prompt_func", side_effect=KeyboardInterrupt):
        run = start(answer="", exit_code=1)

    assert "Aborted" in run.output
    assert not run.served
    assert sorted(folder_tree(folder)) == ["notes.txt"]
    assert start.projects() == {}


def test_a_subfolder_of_a_repository_points_to_its_root(
    start, tmp_path: Path, monkeypatch
):
    folder = _folder(_checkout(tmp_path / "repo") / "sub")
    monkeypatch.chdir(folder)

    run = start()

    assert "open the root of the git repository" in run.output


@pytest.mark.parametrize("name", ["home", "/", "home-link", "cli-data"])
def test_a_refused_current_folder_opens_the_project_list(
    start, tmp_path: Path, monkeypatch, name
):
    folder = tmp_path / name
    monkeypatch.chdir(folder)
    watched = None if name in ("/", "cli-data") else folder_tree(folder)

    run = start()

    assert run.page == "/projects"
    assert start.projects() == {}
    reasons = {"/": "file system root", "cli-data": "the app's data folder"}
    assert reasons.get(name, "is the home folder") in run.output
    assert not (folder / ".pypsa-app").exists()
    if watched is not None:
        assert folder_tree(folder) == watched


@pytest.mark.parametrize("name", ["home", "/", "home-link", "cli-data", "gone"])
def test_a_refused_folder_argument_exits_with_status_2(start, tmp_path: Path, name):
    run = start(tmp_path / name, "--yes", exit_code=2)

    assert not run.served
    assert "Error: " in run.output
    assert start.projects() == {}


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everything")
def test_a_read_only_folder_argument_is_refused_with_a_message(start, tmp_path: Path):
    folder = _checkout(tmp_path / "study")
    folder.chmod(0o555)
    try:
        run = start(folder, exit_code=2)
    finally:
        folder.chmod(0o755)

    assert "study is not writable" in run.output
    assert start.projects() == {}


@pytest.mark.parametrize("argument", [".", "study"])
def test_a_relative_argument_is_read_from_the_current_folder(
    start, tmp_path: Path, monkeypatch, argument
):
    folder = _checkout(tmp_path / "study")
    monkeypatch.chdir(folder if argument == "." else tmp_path)

    run = start(argument)

    assert run.page == f"/projects/{start.projects()[str(folder)]}"


@pytest.mark.parametrize(("args", "exit_code"), [((), 0), ((".",), 2)])
def test_a_deleted_current_folder(start, tmp_path: Path, monkeypatch, args, exit_code):
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    run = start(*args, exit_code=exit_code)

    assert "the current folder no longer exists" in run.output
    assert run.served is (exit_code == 0)
    assert run.page == ("/projects" if exit_code == 0 else None)
    if exit_code == 0:
        # The imports of a real start need a current folder.
        assert Path.cwd() == tmp_path / "home"


def test_a_network_file_in_a_plain_folder_opens_without_a_question(
    start, tmp_path: Path, monkeypatch
):
    folder = _folder(tmp_path / "study")
    (folder / "base.nc").write_bytes(b"x")
    monkeypatch.chdir(folder)

    run = start("base.nc")

    assert run.page == f"/projects/{start.projects()['base']}"
    assert sorted(folder_tree(folder)) == ["base.nc", "notes.txt"]


def test_the_printed_link_carries_the_token_and_the_page(
    start, edges, tmp_path: Path, monkeypatch
):
    folder = _checkout(tmp_path / "study")
    monkeypatch.chdir(folder)

    tokens = []
    edges[0].side_effect = lambda *_, **__: tokens.append(read_token(start.data))

    run = start()

    page = f"/projects/{start.projects()[str(folder)]}"
    [token] = tokens
    assert f"App: http://127.0.0.1:8000{page}?token={token}" in run.output


# --- manage ---------------------------------------------------------------


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """An isolated sqlite database the CLI's own migration step creates."""
    url = f"sqlite:///{tmp_path}/pypsa-app.db"
    settings_override(
        mode="server", infra={"database_url": url}, app={"data_dir": str(tmp_path)}
    )
    return url


def _invoke(*args: str, stdin: str | None = None):
    return CliRunner().invoke(main, ["manage", *args], input=stdin)


def _stored(name: str, db_url: str) -> object:
    engine = create_engine(db_url)
    with Session(engine) as db:
        row = db.get(RuntimeSetting, name)
        value = json.loads(row.value)
    engine.dispose()
    return value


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


@pytest.mark.parametrize(
    "args",
    [
        ("set", "agent.llm_base_url", "https://b.test/v1"),
        ("unset", "agent.llm_base_url"),
    ],
    ids=["set", "unset"],
)
def test_settings_name_the_credential_a_new_address_clears(
    db_url: str, args: tuple[str, ...]
) -> None:
    assert (
        _invoke("settings", "set", "agent.llm_base_url", "https://a.test/v1").exit_code
        == 0
    )
    stored = _invoke("settings", "set", "agent.llm_api_key", stdin="sk-secret-1")
    assert stored.exit_code == 0, stored.output

    result = _invoke("settings", *args)

    assert result.exit_code == 0, result.output
    assert (
        "agent.llm_api_key: cleared, it was saved for the previous address"
        in result.output
    )
    assert "sk-secret-1" not in result.output


def test_settings_set_on_a_boot_field_is_refused(db_url: str) -> None:
    result = _invoke("settings", "set", "mode", "local")

    assert result.exit_code == 1
    assert "mode: " in result.output


def test_settings_set_on_a_restart_field_says_so(db_url: str) -> None:
    result = _invoke("settings", "set", "app.cors_origins", "http://x")

    assert result.exit_code == 0, result.output
    assert "applies after a restart" in result.output


def test_settings_set_parses_json_for_non_text_fields(db_url: str) -> None:
    result = _invoke("settings", "set", "auth.registration_enabled", "false")

    assert result.exit_code == 0, result.output


def test_settings_set_keeps_text_fields_as_is(db_url: str) -> None:
    result = _invoke("settings", "set", "agent.llm_base_url", "123")

    assert result.exit_code == 0, result.output
    assert "123" in _invoke("settings", "get", "agent.llm_base_url").output


def test_settings_set_and_get_mask_a_secret(db_url: str) -> None:
    result = _invoke("settings", "set", "agent.llm_api_key", stdin="sk-very-secret\n")

    assert result.exit_code == 0, result.output
    assert "sk-very-secret" not in result.output
    assert _stored("agent.llm_api_key", db_url) == "sk-very-secret"
    got = _invoke("settings", "get", "agent.llm_api_key")
    assert "sk-very-secret" not in got.output
    assert "value: '***'" in got.output
    assert "sk-very-secret" not in _invoke("settings", "list").output


def test_settings_set_prompts_without_echo_on_a_terminal(db_url: str) -> None:
    with patch("click.testing._NamedTextIOWrapper.isatty", return_value=True):
        result = _invoke(
            "settings", "set", "agent.llm_api_key", stdin="sk-very-secret\n"
        )

    assert result.exit_code == 0, result.output
    assert "sk-very-secret" not in result.output
    assert _stored("agent.llm_api_key", db_url) == "sk-very-secret"


def test_settings_set_refuses_a_secret_argument_without_echoing_it(
    db_url: str, tmp_path: Path
) -> None:
    result = _invoke("settings", "set", "agent.llm_api_key", "sk-very-secret")

    assert result.exit_code == 2
    assert "agent.llm_api_key" in result.output
    assert "pipe the value or type it at the prompt" in result.output
    assert "sk-very-secret" not in result.output
    assert not (tmp_path / "pypsa-app.db").exists()


@pytest.mark.parametrize("stdin", ["", "\n"], ids=["nothing", "newline"])
def test_settings_set_refuses_empty_stdin(db_url: str, stdin: str) -> None:
    result = _invoke("settings", "set", "agent.llm_api_key", stdin=stdin)

    assert result.exit_code == 2
    assert "agent.llm_api_key: empty value" in result.output
    assert "source: default" in _invoke("settings", "get", "agent.llm_api_key").output


def test_settings_set_reads_a_plain_field_from_stdin(db_url: str) -> None:
    result = _invoke("settings", "set", "auth.session_ttl", stdin="7200\n")

    assert result.exit_code == 0, result.output
    assert _stored("auth.session_ttl", db_url) == 7200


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


# --- one app per data folder ----------------------------------------------


@pytest.fixture
def running(tmp_path: Path):
    """Another process holds the data folder of `cli`, and its app answers."""
    data = tmp_path / "cli-data"
    lock = local_instance.acquire(data)
    app = RunningApp(version=VERSION, url="http://127.0.0.1:8123/")
    token = write_token(data)
    code = mint_link_code(data)
    local_instance.publish(data, app)
    with (
        patch("urllib.request.OpenerDirector.open") as health,
        patch("webbrowser.open") as browser,
    ):
        yield SimpleNamespace(
            data=data,
            app=app,
            token=token,
            code=code,
            health=health,
            browser=browser,
        )
    lock.release()


def test_a_second_start_hands_its_folder_over(cli, running):
    calls = cli()

    assert f"App: http://127.0.0.1:8123/projects/p1?token={running.token}\n" in (
        calls.result.output
    )
    base, code = link_in(running.browser.call_args.args[0]).split("?token=")
    assert base == "http://127.0.0.1:8123/projects/p1"
    assert redeem_link_code(running.data, code)
    assert calls.project.called
    assert not calls.uvicorn.called
    assert not calls.thread.called
    assert not calls.migrations.called
    assert not calls.verify.called
    assert "keeps its own settings" not in calls.result.output
    # The running app's secrets and facts are as they were.
    assert read_token(running.data) == running.token
    assert redeem_link_code(running.data, running.code)
    assert local_instance.running_app(running.data) == running.app


@pytest.mark.parametrize(
    "args", [("--port", "8000"), ("--host", "127.0.0.1"), ("--reload",)]
)
def test_a_second_start_says_that_its_options_have_no_effect(cli, running, args):
    calls = cli("--no-browser", *args)

    assert "The running app keeps its own settings" in calls.result.output
    assert not running.browser.called


def test_a_second_start_refuses_another_version(cli, running):
    local_instance.publish(
        running.data, RunningApp(version="0.0.1", url=running.app.url)
    )

    calls = cli(exit_code=1)

    assert "0.0.1" in calls.result.output
    assert VERSION in calls.result.output
    assert not calls.project.called
    assert not calls.migrations.called
    assert not running.browser.called


@pytest.mark.parametrize("silent", ["no-answer", "no-facts"])
def test_a_second_start_gives_up_on_a_silent_holder(cli, running, silent):
    if silent == "no-answer":
        running.health.side_effect = ConnectionRefusedError
    else:
        (running.data / "instance.json").unlink()

    # Every look at the clock is a whole timeout later than the one before.
    with patch("time.monotonic", side_effect=itertools.count(step=HANDOVER_TIMEOUT)):
        calls = cli(exit_code=1)

    assert "does not answer" in calls.result.output
    assert not calls.project.called
    assert read_token(running.data) == running.token


def test_facts_that_change_while_asked_are_not_used(cli, running):
    newer = RunningApp(version=VERSION, url="http://127.0.0.1:8124/")

    def answers(*_args, **_kwargs):
        local_instance.publish(running.data, newer)
        return MagicMock()

    running.health.side_effect = answers
    calls = cli("--no-browser")

    assert "App: http://127.0.0.1:8124/projects/p1?token=" in calls.result.output


@pytest.mark.parametrize("ends", [None, SystemExit(3), RuntimeError("boom")])
def test_the_app_publishes_itself_and_cleans_up(cli, tmp_path: Path, ends):
    data = tmp_path / "cli-data"
    data.mkdir()
    local_instance.publish(data, RunningApp(version="0.0.1", url="http://stale/"))
    seen = []

    def serve(*_args, **_kwargs):
        seen.append(local_instance.running_app(data))
        assert local_instance.acquire(data) is None
        if ends is not None:
            raise ends

    cli.calls.uvicorn.side_effect = serve
    cli(exit_code=0 if ends is None else getattr(ends, "code", 1))

    assert seen == [RunningApp(version=VERSION, url="http://127.0.0.1:8000/")]
    assert local_instance.running_app(data) is None
    assert read_token(data) is None
    local_instance.acquire(data).release()


def test_a_server_takes_no_lock(cli, running):
    os.environ.update(PYPSA_APP_MODE="server", **BUCKET_ENV)

    calls = cli()

    assert calls.uvicorn.called


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("127.0.0.2", "http://127.0.0.2:8000/"),
        ("::1", "http://[::1]:8000/"),
        ("[::1]", "http://[::1]:8000/"),
    ],
)
def test_the_published_url_reaches_the_bind(cli, tmp_path: Path, host, url):
    seen = []
    cli.calls.uvicorn.side_effect = lambda *_, **__: seen.append(
        local_instance.running_app(tmp_path / "cli-data").url
    )

    cli("--host", host, "--unsafe-network", "--no-browser")

    assert seen == [url]


# --- fail-fast on an occupied port ----------------------------------------


@pytest.mark.xdist_group("two-apps")
def test_occupied_port_exits_nonzero(tmp_path: Path):
    """A taken port ends the start before anything says where the app would be."""
    port = app_port()
    with socket.socket() as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.bind(("127.0.0.1", port))
        occupied.listen(1)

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

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "address already in use" in (proc.stdout + proc.stderr).lower()
    assert "token=" not in proc.stdout
    assert not (tmp_path / "data" / "instance.json").exists()
    assert not (tmp_path / "data" / "token").exists()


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
