"""The migrated schema, built once per worker and copied for every test.

`run_migrations()` runs for real on the first copy of each dialect. A copy is a new
SQLite file or a new Postgres database, so no test meets the rows or the DDL of another.
"""

from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import sqlalchemy as sa
from sqlalchemy.engine import Engine

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import database
from pypsa_app.backend.database import build_engine, get_engine
from pypsa_app.backend.migrations import run_migrations
from tests.support import backends
from tests.support.settings import settings_override


def install_schema() -> None:
    """Give the installed engine a database that holds only the migrated schema."""
    engine = get_engine()
    engine.dispose()
    if engine.dialect.name == "sqlite":
        assert engine.url.database, "an in-memory database cannot take a copy"
        path = Path(engine.url.database)
        assert not path.exists() or not path.stat().st_size, "the file holds data"
        path.write_bytes(_sqlite_template())
        return
    name = engine.url.database
    assert name, "the postgres leg needs the worker's database"
    recreate_database(name, template=_postgres_template(name))


def drop_database(name: str) -> None:
    """Drop `name` and its template, with any session still connected."""
    with _admin().connect() as conn:
        for database_name in (name, _template_name(name)):
            conn.execute(
                sa.text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)')
            )
    _postgres_template.cache_clear()


def recreate_database(name: str, template: str | None = None) -> None:
    """Drop `name` and create it again, empty or as a copy of `template`."""
    source = f' TEMPLATE "{template}"' if template else ""
    with _admin().connect() as conn:
        conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(sa.text(f'CREATE DATABASE "{name}"{source}'))


@cache
def _admin() -> Engine:
    """An engine on the server's own database. Needs CREATEDB."""
    server_url = backends.current().postgres_url
    assert server_url, "the postgres leg is off"
    return sa.create_engine(server_url, isolation_level="AUTOCOMMIT")


def _template_name(name: str) -> str:
    return f"{name}_template"


@cache
def _postgres_template(name: str) -> str:
    """The database `name` is copied from, built by the migration."""
    template = _template_name(name)
    recreate_database(template)
    url = _admin().url.set(database=template)
    _migrate(url.render_as_string(hide_password=False))
    return template


@cache
def _sqlite_template() -> bytes:
    """The bytes of a SQLite file the migration built."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / "template.db"
        _migrate(f"sqlite:///{path}")
        return path.read_bytes()


def _migrate(url: str) -> None:
    """Run the real migration on `url`, then put the test's settings and engine back."""
    settings, engine = settings_module.current(), get_engine()
    own = build_engine(url)
    try:
        settings_override(mode="server", infra={"database_url": url})
        database.engine.install(own)
        run_migrations()
    finally:
        own.dispose()
        database.engine.install(engine)
        settings_module.install(settings)
