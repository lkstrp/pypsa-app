"""Command-line interface for PyPSA App.

`pypsa-app [TARGET]` is shorthand for `pypsa-app serve [TARGET]`. TARGET, if
given, is registered as a project (a directory) or opened as a new project
holding it (a network file) before the server starts. `pypsa-app manage` holds
operator maintenance commands that never serve.
"""

import ipaddress
import json
import os
import sys
import threading
import typing
import urllib.error
import urllib.request
import webbrowser
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import click
import uvicorn

from pypsa_app.ports import MAX_PORT, MIN_PORT

if typing.TYPE_CHECKING:
    from collections.abc import Callable

    from pypsa_app.backend.bucket.client import Bucket
    from pypsa_app.backend.services.katalog.publish import Plan
    from pypsa_app.backend.services.runtime_settings import FieldView

VERSION = version("pypsa-app")

# The `src` directory holding this package, the one tree `--reload` watches.
SOURCE_ROOT = Path(__file__).resolve().parent.parent

# Poll interval and give-up timeout before opening the browser.
BROWSER_POLL_SECONDS = 0.25
BROWSER_READY_TIMEOUT = 30.0
WILDCARD_BINDS = frozenset({"0.0.0.0", "::"})  # noqa: S104 names, not a bind
UNSAFE_NETWORK_WARNING = (
    "WARNING: local mode has no authentication. Every client that reaches this port "
    "gets the administrator's access, and the Host check does not stop them."
)

_INFO_ENV_KEYS = (
    "PYPSA_APP_APP_DATA_DIR",
    "PYPSA_APP_INFRA_DATABASE_URL",
    "PYPSA_APP_INFRA_REDIS_URL",
)


def _redact_url(value: str) -> str:
    """Mask the password in a URL's userinfo, returning anything else unchanged."""
    parts = urlsplit(value)
    if not parts.netloc or parts.password is None:
        return value
    userinfo, _, hostport = parts.netloc.rpartition("@")
    user = userinfo.split(":", 1)[0]
    return urlunsplit(parts._replace(netloc=f"{user}:***@{hostport}"))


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
        click.echo(f"  {key}: {_redact_url(os.getenv(key, '(not set)'))}")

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
        "Let local mode bind beyond loopback. Every client that reaches the port "
        "gets the administrator's access."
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
    "--info",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_show_info,
    help="Show information about the installation and exit",
)
def serve(
    target: Path | None,
    host: str | None,
    unsafe_network: bool,  # noqa: FBT001 Click maps the flag to this callback param
    port: int,
    data_dir: Path | None,
    reload: bool,  # noqa: FBT001 Click maps the --reload flag to this callback param
    no_browser: bool,  # noqa: FBT001 same for --no-browser
) -> None:
    """Start the PyPSA app, registering TARGET first if one is given.

    TARGET is a workflow checkout to adopt as a project, or a network file
    (.nc, .h5, .xlsx) to register as a network. Local mode only, a server
    registers through its API.
    """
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
            f"--host {host!r} is not a loopback address and local mode has no "
            "authentication. Pass --unsafe-network to bind it anyway, or use server "
            "mode to share the app."
        )
        raise click.UsageError(msg)

    if target is not None:
        if public:
            msg = "TARGET is local-mode only; a server registers through its API"
            raise click.UsageError(msg)
        _register(target.expanduser().resolve())

    url = f"http://{host}:{port}/"
    if not public:
        # LocalHostMiddleware also accepts requests addressed to this bind.
        os.environ["PYPSA_APP_APP_BIND_HOST"] = host
        if exposed:
            click.echo(UNSAFE_NETWORK_WARNING, err=True)
        if host in WILDCARD_BINDS:
            url = f"http://localhost:{port}/"
    click.echo(f"   App: {url}")
    click.echo(f"   API docs: {url}docs")
    click.echo(f"\n   Database: {_redact_url(app_settings.infra.database_url)}")

    if not public and not no_browser:
        # Daemon, so a failed start does not leave the waiter hanging.
        opener = threading.Thread(target=_open_when_ready, args=[url], daemon=True)
        opener.start()

    # Watch only the source tree: workflow checkouts under the data dir carry
    # their own .py files, and an edit there must not restart the server.
    uvicorn.run(
        "pypsa_app.backend.main:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        reload_dirs=[str(SOURCE_ROOT)] if reload else None,
    )


def _open_when_ready(url: str) -> None:
    """Open the browser once the server answers, or after a timeout."""
    import time  # noqa: PLC0415

    deadline = time.monotonic() + BROWSER_READY_TIMEOUT
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1).close()  # noqa: S310 fixed localhost url
            break
        except (urllib.error.URLError, OSError):
            time.sleep(BROWSER_POLL_SECONDS)
    webbrowser.open(url)


def _register(target: Path) -> None:
    """Adopt ``target`` before the server starts, or exit saying why not.

    Imports are local so `--version` and `--info` never pay for them.
    """
    from pypsa_app.backend.auth.authenticate import ensure_system_user  # noqa: PLC0415
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import (  # noqa: PLC0415
        ForbiddenError,
        NotFoundError,
        UnprocessableError,
    )
    from pypsa_app.backend.migrations import prepare_database  # noqa: PLC0415
    from pypsa_app.backend.observability.bootstrap import bootstrap  # noqa: PLC0415
    from pypsa_app.backend.services.projects import local  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415
    from pypsa_app.backend.workdir.record import (  # noqa: PLC0415
        ACCEPTED_SOURCE_SUFFIXES,
        SUPPORTED_SOURCE_SUFFIXES,
    )

    bootstrap(settings)
    if not target.is_dir() and target.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = (
            f"TARGET must be a directory or one of {ACCEPTED_SOURCE_SUFFIXES}: {target}"
        )
        raise click.UsageError(msg)

    # A drifted database is refused before the CLI writes a project or network
    # row into it.
    prepare_database()

    with new_session() as db:
        user = ensure_system_user(db)
        try:
            if target.is_dir():
                project = local.register_project_dir(db, target, user)
                click.echo(f"   Project: {project.name} ({target})")
            else:
                project = local.open_network_file(db, target, user)
                click.echo(f"   Project: {project.name} ({target})")
        except (ForbiddenError, NotFoundError, UnprocessableError) as exc:
            raise click.ClickException(str(exc)) from exc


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
        return repr(_redact_url(value))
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


@settings_group.command("set")
@click.argument("field")
@click.argument("value")
def settings_set(field: str, value: str) -> None:
    """Store FIELD as VALUE. Text fields take it as is, others parse it as JSON."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import UnprocessableError  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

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
            click.echo(f"{project_id}: failed: {exc}")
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


def _change_katalog(
    change: "Callable[[Bucket], Plan]",
    dry_run: bool,  # noqa: FBT001 passed through from a click flag
) -> None:
    """Run `change` against the Katalog bucket and print its plan."""
    from pypsa_app.backend.bucket.client import BUCKET_ERRORS, Bucket  # noqa: PLC0415
    from pypsa_app.backend.errors import DomainError  # noqa: PLC0415
    from pypsa_app.backend.services.katalog import publish  # noqa: PLC0415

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
    except BUCKET_ERRORS as exc:
        msg = f"the bucket failed: {exc}"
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
