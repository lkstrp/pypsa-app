"""Command-line interface for PyPSA App.

`pypsa-app [TARGET]` is shorthand for `pypsa-app serve [TARGET]`. In local mode
TARGET, the current folder without one, is opened as a project before the server
starts. A directory is registered as one, and a network file gets a new project
holding it. `pypsa-app manage` holds operator maintenance commands that never
serve.
"""

import errno
import http.client
import ipaddress
import json
import os
import shlex
import signal
import socket
import sys
import threading
import time
import typing
import urllib.error
import urllib.request
import webbrowser
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import click
import uvicorn
from click.core import ParameterSource
from uvicorn.supervisors import ChangeReload

from pypsa_app.backend import local_instance
from pypsa_app.backend.local_instance import (
    RunningApp,
    open_url,
    write_link_page,
    write_token,
)
from pypsa_app.ports import MAX_PORT, MIN_PORT
from pypsa_app.redaction import redact_url

if typing.TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket
    from pypsa_app.backend.local_instance import InstanceLock
    from pypsa_app.backend.models import User
    from pypsa_app.backend.services.katalog.publish import Plan
    from pypsa_app.backend.services.projects.local import FolderOpening
    from pypsa_app.backend.services.runtime_settings import FieldView
    from pypsa_app.backend.settings import Settings

VERSION = version("pypsa-app")

# The `src` directory holding this package, the one tree `--reload` watches.
SOURCE_ROOT = Path(__file__).resolve().parent.parent

APP_FACTORY = "pypsa_app.backend.main:create_app"
# Poll interval and give-up timeout before opening the browser.
BROWSER_POLL_SECONDS = 0.25
BROWSER_READY_TIMEOUT = 30.0
# How long a second start waits for the app that holds the data folder.
HANDOVER_TIMEOUT = 30.0
# A literal IPv4 address, as `localhost` may lead to another program on ::1.
WILDCARD_URL_HOSTS = {
    "": "127.0.0.1",
    "0.0.0.0": "127.0.0.1",  # noqa: S104 a name, not a bind
    "::": "localhost",
}
# Never through a proxy, which would answer for an app that is not there.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
UNSAFE_NETWORK_WARNING = (
    "WARNING: anyone with the link has full access to this app, and the traffic is "
    "not encrypted."
)

_INFO_ENV_KEYS = (
    "PYPSA_APP_APP_DATA_DIR",
    "PYPSA_APP_INFRA_DATABASE_URL",
    "PYPSA_APP_INFRA_REDIS_URL",
)


def _show_info(ctx: click.Context, _param: click.Parameter, value: bool) -> None:  # noqa: FBT001 Click passes the flag's value positionally
    """Print installation info and exit, without importing the backend."""
    if not value or ctx.resilient_parsing:
        return

    click.echo("PyPSA Web App - Installation Info")
    click.echo("=" * 60)
    click.echo(f"Version: {VERSION}")
    click.echo(f"Python: {sys.version.split()[0]}")
    click.echo(f"Python executable: {sys.executable}")

    click.echo("\nEnvironment variables:")
    for key in _INFO_ENV_KEYS:
        click.echo(f"  {key}: {redact_url(os.getenv(key, '(not set)'))}")

    click.echo("=" * 60)
    ctx.exit()


def _is_loopback(host: str) -> bool:
    """Whether a bind host is known to stay on loopback."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _export_env_file(
    _ctx: click.Context, _param: click.Parameter, value: Path | None
) -> None:
    """Export the named file for every later settings build, reload and job child."""
    if value is not None:
        # `click.Path` lets a pipe through, which only the first build could read.
        if not value.is_file():
            msg = f"{str(value)!r} is not a regular file"
            raise click.BadParameter(msg)
        os.environ["PYPSA_APP_ENV_FILE"] = str(value.absolute())


_env_file_option = click.option(
    "--env-file",
    envvar="PYPSA_APP_ENV_FILE",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    expose_value=False,
    callback=_export_env_file,
    help="Read settings from this env file. No file is read unless named.",
)


class _DefaultGroup(click.Group):
    """A group that runs `serve` unless the first argument names a command."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        if not args or args[0] not in {*self.commands, *ctx.help_option_names}:
            args = ["serve", *args]
        return super().parse_args(ctx, args)


@click.group(
    cls=_DefaultGroup,
    help=(
        "Run the PyPSA app. With no command, runs `serve`; "
        "see `pypsa-app serve --help`."
    ),
)
def main() -> None:
    pass


@main.command(
    epilog="Operator maintenance commands: pypsa-app manage --help",
)
@click.version_option(version=VERSION, prog_name="pypsa-app")
@click.argument(
    "target",
    required=False,
    type=click.Path(path_type=Path),
)
@click.option(
    "--host",
    default=None,
    help="Host to bind to (default: 0.0.0.0 in server mode, 127.0.0.1 otherwise)",
)
@click.option(
    "--unsafe-network",
    is_flag=True,
    help=(
        "Let local mode bind beyond loopback. Anyone with the link has full access, "
        "and the traffic is not encrypted."
    ),
)
@click.option(
    "--port",
    default=8000,
    type=click.IntRange(MIN_PORT, MAX_PORT),
    help="Port to bind to",
    show_default=True,
)
@click.option(
    "--data-dir",
    type=click.Path(path_type=Path),
    help="Override the directory for application data and network files",
)
@_env_file_option
@click.option("--reload", is_flag=True, help="Enable auto-reload on code changes")
@click.option(
    "--no-browser", is_flag=True, help="Do not open a browser window on startup"
)
@click.option(
    "--yes",
    "-y",
    "assume_yes",
    is_flag=True,
    help="Open a folder without git as a project without asking.",
)
@click.option(
    "--info",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_show_info,
    help="Show information about the installation and exit",
)
def serve(  # noqa: PLR0913, PLR0917 one parameter per click option
    target: Path | None,
    host: str | None,
    unsafe_network: bool,  # noqa: FBT001 Click maps the flag to this callback param
    port: int,
    data_dir: Path | None,
    reload: bool,  # noqa: FBT001 Click maps the --reload flag to this callback param
    no_browser: bool,  # noqa: FBT001 same for --no-browser
    assume_yes: bool,  # noqa: FBT001 same for --yes
) -> None:
    """Start the PyPSA app and open TARGET, the current folder without one.

    TARGET is a folder to open as a project, or a .nc network file to open
    in a new one. Local mode only, a server registers through its API.
    """
    # First, as the imports below fail in a deleted current folder.
    cwd_gone = _leave_deleted_folder(target, data_dir)
    if data_dir:
        os.environ["PYPSA_APP_APP_DATA_DIR"] = str(data_dir)
    # The file host's local port and the allowed app origins derive from it.
    # Set before the settings build below, so a port they refuse stops here.
    os.environ["PYPSA_APP_APP_PORT"] = str(port)

    from pydantic import ValidationError  # noqa: PLC0415

    from pypsa_app.backend.settings import Settings  # noqa: PLC0415

    # A fresh instance, not installed, so the app factory still builds its own.
    # It reads the env file the way the app does, so the two agree on the mode.
    try:
        app_settings = Settings()
    except ValidationError as exc:
        raise click.ClickException(str(exc)) from exc
    public = app_settings.serves_publicly
    if host is None:
        host = "0.0.0.0" if public else "127.0.0.1"  # noqa: S104

    exposed = not public and not _is_loopback(host)
    # Before TARGET is registered, so a refused start writes nothing.
    if exposed and not unsafe_network:
        msg = (
            f"--host {host!r} is not a loopback address. Anyone with the link would "
            "have full access, and the traffic is not encrypted. Pass "
            "--unsafe-network to bind it anyway, or use server mode to share the app."
        )
        raise click.UsageError(msg)

    if not public:
        # LocalHostMiddleware also accepts requests addressed to this bind. Set
        # before the folder is opened, which builds the settings the app keeps.
        os.environ["PYPSA_APP_APP_BIND_HOST"] = host
        _start_local(
            app_settings,
            target,
            host=host,
            port=port,
            reload=reload,
            cwd_gone=cwd_gone,
            assume_yes=assume_yes,
            no_browser=no_browser,
            exposed=exposed,
        )
        return
    if target is not None:
        msg = "TARGET is local-mode only; a server registers through its API"
        raise click.UsageError(msg)
    _require_server_packages(app_settings)

    url = f"http://{host}:{port}/"
    _echo_addresses(url, url, app_settings)
    _run_uvicorn(APP_FACTORY, **_uvicorn_options(host, port, reload=reload))


def _require_server_packages(config: "Settings") -> None:
    """Stop a server that lacks a package, before it builds a database engine."""
    from pypsa_app.backend.extras import (  # noqa: PLC0415
        MissingServerPackageError,
        require_server_packages,
    )

    try:
        require_server_packages(config)
    except MissingServerPackageError as exc:
        raise click.ClickException(str(exc)) from exc


def _start_local(  # noqa: PLR0913 the options of one start
    app_settings: "Settings",
    target: Path | None,
    *,
    host: str,
    port: int,
    reload: bool,
    cwd_gone: bool,
    assume_yes: bool,
    no_browser: bool,
    exposed: bool,
) -> None:
    """Serve as the one app of the data folder, or hand TARGET to the running one."""
    data_dir = app_settings.data_dir_path
    holder = _lock_or_running_app(data_dir)
    if isinstance(holder, RunningApp):
        given = click.get_current_context().get_parameter_source
        _hand_over(
            data_dir,
            holder,
            target,
            cwd_gone=cwd_gone,
            assume_yes=assume_yes,
            no_browser=no_browser,
            own_settings=any(
                given(name) is ParameterSource.COMMANDLINE
                for name in ("host", "port", "reload")
            ),
        )
        return

    # So that a terminated app cleans up too, uvicorn raises the signal again.
    previous = signal.signal(signal.SIGTERM, _exit_on_signal)
    sockets: list[socket.socket] = []
    try:
        local_instance.clear(data_dir)
        # Bound before anything says where the app is, so that whatever answers
        # there is this start.
        sockets = _bind(host, port)
        page = _start_page(target, cwd_gone=cwd_gone, assume_yes=assume_yes, new=True)
        if exposed:
            click.echo(UNSAFE_NETWORK_WARNING, err=True)
        url = _local_url(host, port)
        # Written here, so that every reload child reads the same token.
        link = open_url(url, page, write_token(data_dir))
        local_instance.publish(data_dir, RunningApp(version=VERSION, url=url))
        _echo_addresses(link, url, app_settings)
        if not no_browser:
            # Daemon, so a failed start does not leave the waiter hanging.
            opener = threading.Thread(
                target=_open_when_ready, args=[url, data_dir, page], daemon=True
            )
            opener.start()
        # Held past uvicorn's close, so the port stays taken until the token is gone.
        _run_uvicorn(
            APP_FACTORY,
            sockets=[sock.dup() for sock in sockets],
            **_uvicorn_options(host, port, reload=reload),
        )
    finally:
        local_instance.clear(data_dir)
        for sock in sockets:
            sock.close()
        signal.signal(signal.SIGTERM, previous)
        holder.release()


def _lock_or_running_app(data_dir: Path) -> "InstanceLock | RunningApp":
    """Take the data folder's lock, or wait for the app that holds it to answer."""
    from pypsa_app.backend.errors import DomainError  # noqa: PLC0415

    deadline = time.monotonic() + HANDOVER_TIMEOUT
    while True:
        try:
            lock = local_instance.acquire(data_dir)
        except DomainError as exc:
            raise click.ClickException(exc.detail) from exc
        except OSError as exc:
            raise click.ClickException(str(exc)) from exc
        if lock is not None:
            return lock
        app = local_instance.running_app(data_dir)
        # Read again after the answer, as a new holder first removes an old file.
        if app and _answers(app.url) and local_instance.running_app(data_dir) == app:
            return app
        if time.monotonic() >= deadline:
            msg = (
                f"Another pypsa-app holds the data folder {data_dir} "
                "but does not answer."
            )
            raise click.ClickException(msg)
        time.sleep(BROWSER_POLL_SECONDS)


def _hand_over(
    data_dir: Path,
    app: RunningApp,
    target: Path | None,
    *,
    cwd_gone: bool,
    assume_yes: bool,
    no_browser: bool,
    own_settings: bool,
) -> None:
    """Register TARGET and open its page in the running app, which is left alone."""
    if app.version != VERSION:
        msg = (
            f"pypsa-app {app.version} runs on this data folder, this is {VERSION}. "
            "Stop it first."
        )
        raise click.ClickException(msg)
    page = _start_page(target, cwd_gone=cwd_gone, assume_yes=assume_yes, new=False)
    token = local_instance.read_token(data_dir)
    if token is None:
        msg = "The running pypsa-app has stopped, start it again."
        raise click.ClickException(msg)
    click.echo(f"   App: {open_url(app.url, page, token)}")
    if own_settings:
        click.echo(
            "   The running app keeps its own settings, "
            "--host, --port and --reload have no effect."
        )
    if not no_browser:
        webbrowser.open(write_link_page(data_dir, app.url, page))


def _start_page(
    target: Path | None, *, cwd_gone: bool, assume_yes: bool, new: bool
) -> str:
    if cwd_gone and target is None:
        return "/projects"
    return _open_target(target, assume_yes=assume_yes, migrate=new)


def _local_url(host: str, port: int) -> str:
    """Return the URL under which this computer reaches an app bound to `host`."""
    host = WILDCARD_URL_HOSTS.get(host, host)
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/"


def _bind(host: str, port: int) -> list[socket.socket]:
    """Listen on every address of `host`, as asyncio would."""
    sockets: list[socket.socket] = []
    try:
        found = socket.getaddrinfo(
            host.strip("[]") or None,
            port,
            type=socket.SOCK_STREAM,
            flags=socket.AI_PASSIVE,
        )
        unavailable = OSError(errno.EADDRNOTAVAIL, os.strerror(errno.EADDRNOTAVAIL))
        for family, kind, proto, _, address in dict.fromkeys(found):
            try:
                sock = socket.socket(family, kind, proto)
            except OSError as exc:
                unavailable = exc  # No IPv6 here, say.
                continue
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind(address)
                sock.listen()
            except OSError as exc:
                sock.close()
                if exc.errno != errno.EADDRNOTAVAIL:
                    raise
                unavailable = exc
            else:
                sockets.append(sock)
        if not sockets:
            raise unavailable
    except OSError as exc:
        for sock in sockets:
            sock.close()
        msg = (
            f"Cannot listen on {host} port {port}: {exc.strerror}. "
            "Stop the program that holds it, or pass --port."
        )
        raise click.ClickException(msg) from exc
    return sockets


def _uvicorn_options(host: str, port: int, *, reload: bool) -> dict[str, typing.Any]:
    # Watch only the source tree: workflow checkouts under the data dir carry
    # their own .py files, and an edit there must not restart the server.
    return {
        "factory": True,
        "host": host,
        "port": port,
        "reload": reload,
        "reload_dirs": [str(SOURCE_ROOT)] if reload else None,
    }


def _run_uvicorn(
    app: str, *, sockets: list[socket.socket] | None = None, **options: typing.Any
) -> None:
    """`uvicorn.run`, which cannot take sockets that are bound already."""
    if sockets is None:
        uvicorn.run(app, **options)
        return
    config = uvicorn.Config(app, workers=1, **options)
    server = uvicorn.Server(config)
    try:
        if config.should_reload:
            ChangeReload(config, target=server.run, sockets=sockets).run()
        else:
            server.run(sockets=sockets)
    except KeyboardInterrupt:
        pass
    if not server.started and not config.should_reload:
        sys.exit(3)  # uvicorn's status for a failed startup


def _exit_on_signal(signum: int, _frame: object) -> None:
    sys.exit(128 + signum)


def _echo_addresses(link: str, url: str, app_settings: "Settings") -> None:
    click.echo(f"   App: {link}")
    if app_settings.api_docs_enabled:
        click.echo(f"   API docs: {url}docs")
    click.echo(f"\n   Database: {redact_url(app_settings.infra.database_url)}")


def _answers(url: str) -> bool:
    try:
        _DIRECT.open(f"{url}health", timeout=1).close()
    except urllib.error.HTTPError:
        return True  # An unhealthy app answers too.
    except (OSError, ValueError, http.client.HTTPException):
        return False
    return True


def _open_when_ready(url: str, data_dir: Path, page: str) -> None:
    """Open the browser at `page` once the server answers, or after a timeout.

    It gets a private page that leads there, as other accounts can read a
    command line.
    """
    deadline = time.monotonic() + BROWSER_READY_TIMEOUT
    while time.monotonic() < deadline and not _answers(url):
        time.sleep(BROWSER_POLL_SECONDS)
    webbrowser.open(write_link_page(data_dir, url, page))


def _leave_deleted_folder(target: Path | None, data_dir: Path | None) -> bool:
    """Move to the home folder if the current one is gone, True if it was.

    A relative path would then mean another place, so it is a usage error.
    """
    try:
        Path.cwd()
    except FileNotFoundError as exc:
        msg = "the current folder no longer exists"
        given = (path.expanduser() for path in (target, data_dir) if path is not None)
        if not all(path.is_absolute() for path in given):
            raise click.UsageError(msg) from exc
        click.echo(f"   {msg}")
        os.chdir(Path.home())
        return True
    return False


def _open_target(target: Path | None, *, assume_yes: bool, migrate: bool) -> str:
    """Open the database and return the page to open.

    `migrate` is for the start that becomes the app, never for a second one.

    Imports are local so `--version` and `--info` never pay for them.
    """
    from pypsa_app.backend.auth.authenticate import ensure_system_user  # noqa: PLC0415
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.migrations import prepare_database  # noqa: PLC0415
    from pypsa_app.backend.observability.bootstrap import bootstrap  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415

    bootstrap(settings)
    # A drifted database is refused before the CLI writes a project or network
    # row into it.
    if migrate:
        prepare_database()
    with new_session() as db:
        user = ensure_system_user(db)
        return _choose_page(db, target, user, assume_yes=assume_yes)


def _choose_page(
    db: "Session", target: Path | None, user: "User", *, assume_yes: bool
) -> str:
    """Open `target`, or the current folder without one, and return its page.

    A folder that is not made a project leads to the project list. A refused
    `target` is a usage error.
    """
    from pypsa_app.backend.errors import DomainError  # noqa: PLC0415
    from pypsa_app.backend.services.projects import local  # noqa: PLC0415
    from pypsa_app.backend.workdir.folders import is_folder  # noqa: PLC0415
    from pypsa_app.backend.workdir.record import (  # noqa: PLC0415
        REFUSED_SOURCE_FORMATS,
        SUPPORTED_SOURCE_SUFFIXES,
        source_refusal,
    )

    project_list = "/projects"
    path = Path.cwd() if target is None else target.expanduser().resolve()

    try:
        network = (
            target is not None
            and not is_folder(path)
            and path.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES
        )
        if network:
            project = local.open_network_file(db, path, user)
        else:
            if os.path.exists(path) and not is_folder(path):  # noqa: PTH110 no PermissionError
                if path.suffix.lower() in REFUSED_SOURCE_FORMATS:
                    msg = source_refusal(path.name)
                else:
                    msg = (
                        "TARGET must be a directory or a network file "
                        f"({', '.join(SUPPORTED_SOURCE_SUFFIXES)}): {path}"
                    )
                raise click.UsageError(msg)
            opening = local.inspect_folder(db, path)
            if opening.reason is not None:
                if target is not None:
                    raise click.UsageError(opening.reason)
                click.echo(f"   {opening.reason}")
                return project_list
            if opening.kind == "plain" and not _accepts_plain(
                opening, assume_yes=assume_yes
            ):
                return project_list
            project = local.register_project_dir(db, opening.path, user)
    except DomainError as exc:
        raise click.ClickException(exc.detail) from exc
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"   Project: {project.name} ({path})")
    return f"/projects/{project.id}"


def _accepts_plain(opening: "FolderOpening", *, assume_yes: bool) -> bool:
    """Say what a folder without git lacks, and whether to make it a project."""
    click.echo(
        f"   {opening.path.name} has no git. Viewing networks and chat work, "
        "runs, diffs and undo need git."
    )
    if opening.inside_repository:
        click.echo("   For runs, open the root of the git repository around it.")
    if assume_yes:
        return True
    if sys.stdin is None or not sys.stdin.isatty():
        command = ["pypsa-app", str(opening.path), "--yes"]
        if data_dir := os.environ.get("PYPSA_APP_APP_DATA_DIR"):
            command += ["--data-dir", data_dir]
        if env_file := os.environ.get("PYPSA_APP_ENV_FILE"):
            command += ["--env-file", env_file]
        click.echo(f"   To open it as a project, run: {shlex.join(command)}")
        return False
    return click.confirm("Open this folder as a project?", default=False)


@main.group()
@_env_file_option
def manage() -> None:
    """Operator commands for a pypsa-app server-mode deployment.

    They open a session against `PYPSA_APP_INFRA_DATABASE_URL` and never serve.
    """


def _prepare_db(*, repair: bool = False) -> None:
    """Create the data dir, upgrade to head and refuse a drifted schema.

    It also installs the stored overrides. `repair` leaves out the stored values
    the app would refuse to start with, so that they can be fixed.
    """
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.migrations import prepare_database  # noqa: PLC0415
    from pypsa_app.backend.observability.bootstrap import bootstrap  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415
    from pypsa_app.backend.settings import (  # noqa: PLC0415
        StoredSettingsRefusedError,
        settings,
    )

    if settings.serves_publicly:
        _require_server_packages(settings)
    bootstrap(settings)
    prepare_database()
    with new_session() as db:
        try:
            runtime_settings.reload(db, at_boot=True, repair=repair)
        except StoredSettingsRefusedError as exc:
            raise click.ClickException(str(exc)) from exc


@manage.group("settings")
def settings_group() -> None:
    """List, read, set and unset stored settings."""


def _refused(exc: Exception) -> click.ClickException:
    return click.ClickException(getattr(exc, "detail", None) or str(exc))


def _wants_text(name: str) -> bool:
    from pypsa_app.backend.settings import FIELDS  # noqa: PLC0415

    annotation = FIELDS[name].info.annotation
    return annotation is str or set(typing.get_args(annotation)) == {str, type(None)}


def _shown(name: str, value: object) -> str:
    """Repr a setting's value with secrets and URL passwords masked."""
    from pypsa_app.backend.settings import FIELD_SECRETS  # noqa: PLC0415

    if value and name in FIELD_SECRETS:
        return repr("***")
    if isinstance(value, str):
        return repr(redact_url(value))
    return repr(value)


def _view(name: str) -> "FieldView":
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    for view in runtime_settings.describe():
        if view.name == name:
            return view
    msg = f"{name}: no such setting"
    raise click.ClickException(msg)


@settings_group.command("list")
def settings_list() -> None:
    """Print every setting with its value, source and class."""
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    _prepare_db(repair=True)
    for v in runtime_settings.describe():
        pinned = " (pinned by the environment)" if v.pinned else ""
        click.echo(
            f"{v.name} {_shown(v.name, v.value)} {v.source} {v.editable}{pinned}"
        )


@settings_group.command("get")
@click.argument("field")
def settings_get(field: str) -> None:
    """Print a setting's value, source, default, class and scope."""
    _prepare_db(repair=True)
    v = _view(field)
    click.echo(f"value: {_shown(field, v.value)}")
    click.echo(f"source: {v.source}")
    click.echo(f"default: {_shown(field, v.default)}")
    click.echo(f"class: {v.editable}")
    click.echo(f"scope: {v.scope}")


def _read_value(field: str) -> str:
    """Read FIELD's value from a hidden prompt, or from piped standard input."""
    if sys.stdin.isatty():
        return click.prompt(field, hide_input=True)
    value = sys.stdin.read().removesuffix("\n")
    if not value:
        msg = f"{field}: empty value"
        raise click.UsageError(msg)
    return value


@settings_group.command("set")
@click.argument("field")
@click.argument("value", required=False)
def settings_set(field: str, value: str | None) -> None:
    """Store FIELD as VALUE. Text fields take it as is, others parse it as JSON.

    Without VALUE it is read from standard input, or prompted for on a terminal.
    A secret is only taken that way.
    """
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import UnprocessableError  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415
    from pypsa_app.backend.settings import FIELD_SECRETS  # noqa: PLC0415

    if value is None:
        value = _read_value(field)
    elif field in FIELD_SECRETS:
        msg = (
            f"{field} is a secret and is not taken as an argument: "
            "pipe the value or type it at the prompt."
        )
        raise click.UsageError(msg)
    _prepare_db(repair=True)
    parsed: object = value
    if field in _field_names() and not _wants_text(field):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = value
    with new_session() as db:
        try:
            report = runtime_settings.write(db, {field: parsed}, actor="cli")
        except UnprocessableError as exc:
            raise _refused(exc) from exc
    click.echo(f"{field}: {_shown(field, _view(field).value)}")
    if report.changed.get(field) == "restart":
        click.echo("applies after a restart")


@settings_group.command("unset")
@click.argument("field")
def settings_unset(field: str) -> None:
    """Drop FIELD's stored override so it falls back to its default."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import UnprocessableError  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    _prepare_db(repair=True)
    with new_session() as db:
        try:
            report = runtime_settings.unset(db, field, actor="cli")
        except UnprocessableError as exc:
            raise _refused(exc) from exc
    if field not in report.changed:
        click.echo(f"{field}: unset")
        return
    click.echo(f"{field}: {_shown(field, _view(field).value)}")
    if report.changed.get(field) == "restart":
        click.echo("applies after a restart")


def _field_names() -> frozenset[str]:
    from pypsa_app.backend.settings import FIELDS  # noqa: PLC0415

    return frozenset(FIELDS)


@manage.command("publish-all")
def publish_all() -> None:
    """Publish every provisioned project's workdir as a snapshot (server mode)."""
    import sqlalchemy as sa  # noqa: PLC0415

    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.models import Project  # noqa: PLC0415
    from pypsa_app.backend.services.projects import publish  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415
    from pypsa_app.backend.workdir.paths import project_dir  # noqa: PLC0415

    if not settings.store_bucket_enabled:
        msg = "publish-all needs PYPSA_APP_MODE=server"
        raise click.UsageError(msg)
    _prepare_db()
    with new_session() as db:
        projects = [
            (p.id, project_dir(p))
            for p in db.scalars(sa.select(Project).where(Project.path.is_(None)))
        ]
    failed = 0
    for project_id, workdir in projects:
        if not workdir.is_dir():
            continue
        try:
            result = publish.publish_project(project_id, cause="backfill")
        except Exception as exc:  # noqa: BLE001 one project's failure must not stop the rest
            failed += 1
            click.echo(f"{project_id}: failed: {_with_cause(exc)}")
            continue
        if result.written:
            click.echo(f"{project_id}: published version {result.version}")
        else:
            click.echo(f"{project_id}: unchanged")
    if failed:
        msg = f"{failed} of {len(projects)} projects failed"
        raise click.ClickException(msg)


@manage.command("reindex")
def reindex_cmd() -> None:
    """Rebuild cache pointers and snapshot versions from the bucket (server mode)."""
    from pypsa_app.backend.bucket import require_bucket  # noqa: PLC0415
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import ConflictError  # noqa: PLC0415
    from pypsa_app.backend.services.store import reindex  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415

    if not settings.store_bucket_enabled:
        msg = "reindex needs PYPSA_APP_MODE=server"
        raise click.UsageError(msg)
    _prepare_db()
    try:
        with new_session() as db:
            report = reindex.reindex(db, require_bucket())
    except ConflictError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"restored {report.pointers} pointers and {report.snapshots} snapshots, "
        f"updated {report.projects_updated} projects"
    )
    for key in report.orphans:
        click.echo(f"orphan (unknown project): {key}")
    for key in report.unparseable:
        click.echo(f"unparseable: {key}")
    for key in report.incomplete:
        click.echo(f"incomplete (blobs missing): {key}")


_KATALOG_ENV = (
    "KATALOG_S3_ENDPOINT",
    "KATALOG_S3_BUCKET",
    "KATALOG_S3_REGION",
    "KATALOG_S3_ACCESS_KEY_ID",
    "KATALOG_S3_SECRET_ACCESS_KEY",
)

_DRY_RUN = click.option(
    "--dry-run", is_flag=True, help="Print the changes without making them"
)


@main.group()
def katalog() -> None:
    """Publish runs to the Katalog's bucket (maintainers).

    The bucket and its write key come from KATALOG_S3_ENDPOINT, KATALOG_S3_BUCKET,
    KATALOG_S3_REGION, KATALOG_S3_ACCESS_KEY_ID and KATALOG_S3_SECRET_ACCESS_KEY.
    """


def _with_cause(exc: Exception) -> str:
    """Return the error's text, followed by that of its cause."""
    return str(exc) if exc.__cause__ is None else f"{exc} ({exc.__cause__})"


def _change_katalog(
    change: "Callable[[Bucket], Plan]",
    dry_run: bool,  # noqa: FBT001 passed through from a click flag
) -> None:
    """Run `change` against the Katalog bucket and print its plan."""
    from pypsa_app.backend.bucket.types import BucketUnavailableError  # noqa: PLC0415
    from pypsa_app.backend.errors import DomainError  # noqa: PLC0415
    from pypsa_app.backend.extras import MissingServerPackageError  # noqa: PLC0415
    from pypsa_app.backend.services.katalog import publish  # noqa: PLC0415

    try:
        from pypsa_app.backend.bucket.client import Bucket  # noqa: PLC0415
    except MissingServerPackageError as exc:
        raise click.ClickException(str(exc)) from exc

    missing = [name for name in _KATALOG_ENV if not os.environ.get(name)]
    if missing:
        msg = f"set {', '.join(missing)}"
        raise click.ClickException(msg)
    endpoint, name, region, key, secret = (os.environ[n] for n in _KATALOG_ENV)
    try:
        bucket = Bucket(
            endpoint=endpoint,
            name=name,
            access_key_id=key,
            secret_access_key=secret,
            region=region,
            presign_seconds=0,
        )
    except ValueError as exc:
        msg = f"invalid bucket settings: {exc}"
        raise click.ClickException(msg) from exc
    try:
        # Listed first, since the change deletes some of them.
        sizes = {o.key: o.size for o in bucket.list_objects(publish.OBJECTS)}
        plan = change(bucket)
    except DomainError as exc:
        raise click.ClickException(exc.detail) from exc
    except BucketUnavailableError as exc:
        msg = f"the bucket failed: {_with_cause(exc)}"
        raise click.ClickException(msg) from exc
    for upload in plan.uploads:
        click.echo(f"upload {publish.OBJECTS}{upload.sha256} ({upload.size} bytes)")
    for row in plan.retired:
        click.echo(f"{row.state} {row.id} v{row.version}")
    for object_key in plan.deletions:
        click.echo(f"delete {object_key} ({sizes[object_key]} bytes)")
    if dry_run:
        click.echo("dry run, nothing changed")


@katalog.command("publish")
@click.argument(
    "entries",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--files",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Directory holding <run>/<file path> for each entry",
)
@click.option("--reason", help="Why a higher version supersedes the published one")
@_DRY_RUN
def katalog_publish(
    entries: tuple[Path, ...],
    files: Path,
    reason: str | None,
    dry_run: bool,  # noqa: FBT001 Click maps the flag to this callback param
) -> None:
    """Check, convert and upload the runs of ENTRIES."""
    from pypsa_app.backend.services.katalog import publish  # noqa: PLC0415

    _change_katalog(
        lambda bucket: publish.publish_runs(
            bucket,
            list(entries),
            files,
            reason=reason,
            now=datetime.now(UTC),
            dry_run=dry_run,
        ),
        dry_run,
    )


@katalog.command("withdraw")
@click.argument("run")
@click.option("--reason", required=True, help="Why the run is withdrawn")
@_DRY_RUN
def katalog_withdraw(run: str, reason: str, dry_run: bool) -> None:  # noqa: FBT001
    """Take RUN out of the Katalog."""
    from pypsa_app.backend.services.katalog import publish  # noqa: PLC0415

    _change_katalog(
        lambda bucket: publish.withdraw_run(
            bucket, run, reason=reason, now=datetime.now(UTC), dry_run=dry_run
        ),
        dry_run,
    )


@katalog.command("clean")
@_DRY_RUN
def katalog_clean(dry_run: bool) -> None:  # noqa: FBT001
    """Delete the objects no run has named for 30 days."""
    from pypsa_app.backend.services.katalog import publish  # noqa: PLC0415

    _change_katalog(
        lambda bucket: publish.clean(bucket, now=datetime.now(UTC), dry_run=dry_run),
        dry_run,
    )


@katalog.command("files")
@click.argument(
    "directory", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
def katalog_files(directory: Path) -> None:
    """Print the files: block of the entry of the run in DIRECTORY."""
    from pypsa_app.backend.errors import DomainError  # noqa: PLC0415
    from pypsa_app.backend.services.katalog import publish  # noqa: PLC0415

    try:
        click.echo(publish.files_block(directory), nl=False)
    except DomainError as exc:
        raise click.ClickException(exc.detail) from exc


if __name__ == "__main__":
    main()
