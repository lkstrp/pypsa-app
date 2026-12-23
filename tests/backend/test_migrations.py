"""Alembic schema checks and the boot guard against drift.

The built-in pytest-alembic checks are re-exported so pytest collects them. The
rest exercises `pypsa_app.backend.migrations`: `verify_schema` against a live
database and the startup refusal `create_app` wires into its lifespan.
"""

import threading
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pytest_alembic.tests import (  # noqa: F401
    test_model_definitions_match_ddl,
    test_single_head_revision,
    test_upgrade,
)
from sqlalchemy import Engine, event, inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from pypsa_app.backend import migrations
from pypsa_app.backend.database import SweepLock, get_engine, new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import (
    SchemaDriftError,
    prepare_database,
    run_migrations,
    verify_schema,
)
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from tests.support.app import LOCAL_BASE_URL
from tests.support.settings import settings_override
from tests.support.worker import IdleWorker

_ALEMBIC_DIR = Path(__file__).parent.parent.parent / "src/pypsa_app/backend/alembic"


def _script() -> ScriptDirectory:
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    return ScriptDirectory.from_config(cfg)


def _current_head() -> str:
    """The revision id at the head of this build's chain."""
    head = _script().get_current_head()
    assert head is not None
    return head


def _stamp(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def test_alembic_keeps_a_single_baseline_revision() -> None:
    """Pins the squash, so an appended revision fails CI."""
    script = _script()

    assert len(list(script.walk_revisions())) == 1
    assert script.get_base() == _current_head()


def test_verify_schema_passes_on_a_freshly_migrated_database(
    db_engine: Engine,
) -> None:
    run_migrations()

    verify_schema(db_engine)  # no raise


def test_a_fresh_upgrade_has_documents_and_no_report_or_map_table(
    db_engine: Engine,
) -> None:
    run_migrations()

    tables = set(inspect(db_engine).get_table_names())
    assert {"report_cells", "report_runs", "reports", "map_documents"}.isdisjoint(
        tables
    )
    assert {"documents", "document_versions"} <= tables
    verify_schema(db_engine)  # no raise


def test_usernames_differing_only_in_case_violate_the_index(
    db_engine: Engine,
) -> None:
    run_migrations()
    with new_session() as s:
        s.add(User(username="Alice"))
        s.commit()
        s.add(User(username="alice"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_verify_schema_flags_a_stray_column(db_engine: Engine) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))

    with pytest.raises(SchemaDriftError) as excinfo:
        verify_schema(db_engine)

    message = str(excinfo.value)
    assert "remove_column: users.stray" in message
    assert "recreate the database" in message or "delete the database file" in message


def test_verify_schema_flags_a_dropped_index(db_engine: Engine) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_users_status"))

    with pytest.raises(SchemaDriftError) as excinfo:
        verify_schema(db_engine)

    assert "ix_users_status" in str(excinfo.value)


def test_run_migrations_refuses_an_unknown_stamped_revision(
    db_engine: Engine,
) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'deadbeef'"))

    with pytest.raises(SchemaDriftError) as excinfo:
        run_migrations()

    message = str(excinfo.value)
    assert "deadbeef" in message
    assert _current_head() in message


def test_run_migrations_resets_on_unknown_revision_when_enabled(
    db_engine: Engine,
) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'deadbeef'"))
    settings_override(mode="server", infra={"db_reset_on_drift": True})

    run_migrations()  # no raise: drops and rebuilds from scratch

    verify_schema(db_engine)  # clean schema, stray column gone


def test_prepare_database_resets_a_drifted_known_revision_when_enabled(
    tmp_path: Path,
) -> None:
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    run_migrations()
    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))
    settings_override(
        mode="server",
        app={"data_dir": str(tmp_path)},
        infra={"db_reset_on_drift": True},
    )

    prepare_database()  # stamp is head, schema differs: reset and rebuild

    verify_schema(get_engine())
    columns = {c["name"] for c in inspect(get_engine()).get_columns("users")}
    assert "stray" not in columns
    assert _stamp(get_engine()) == _current_head()


def _unstamp_head_db(tmp_path: Path) -> None:
    """A head schema with no stamp: the upgrade replays the baseline and fails."""
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    run_migrations()
    with get_engine().begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))


def test_prepare_database_resets_when_the_upgrade_fails_when_enabled(
    tmp_path: Path,
) -> None:
    _unstamp_head_db(tmp_path)
    settings_override(
        mode="server",
        app={"data_dir": str(tmp_path)},
        infra={"db_reset_on_drift": True},
    )

    prepare_database()  # upgrade fails on the drifted schema: reset and rebuild

    verify_schema(get_engine())
    assert _stamp(get_engine()) == _current_head()


def test_prepare_database_resets_an_unreadable_stamp_when_enabled(
    tmp_path: Path,
) -> None:
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    run_migrations()
    with get_engine().begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("CREATE TABLE alembic_version (other VARCHAR(32))"))
    settings_override(
        mode="server",
        app={"data_dir": str(tmp_path)},
        infra={"db_reset_on_drift": True},
    )

    prepare_database()

    verify_schema(get_engine())
    assert _stamp(get_engine()) == _current_head()


def _head_db_with_a_user(tmp_path: Path) -> None:
    """A migrated database holding one user, booted with the reset on."""
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    run_migrations()
    with new_session() as db:
        db.add(User(username="keep-me"))
        db.commit()
    settings_override(
        mode="server",
        app={"data_dir": str(tmp_path)},
        infra={"db_reset_on_drift": True},
    )


def _user_kept() -> bool:
    with new_session() as db:
        return db.scalar(select(User).where(User.username == "keep-me")) is not None


def test_a_lost_upgrade_race_keeps_the_winners_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _head_db_with_a_user(tmp_path)
    real = command.upgrade
    calls: list[int] = []

    def loser(cfg: Config, rev: str) -> None:
        # The loser read no stamp before the winner committed, so it replays the
        # baseline DDL over the winner's tables.
        calls.append(1)
        if len(calls) == 1:
            with get_engine().begin() as conn:
                conn.execute(text("CREATE TABLE users (id INTEGER)"))
        real(cfg, rev)

    monkeypatch.setattr(command, "upgrade", loser)

    prepare_database()

    assert _user_kept()
    assert _stamp(get_engine()) == _current_head()


def _fail_first_upgrade(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    real = command.upgrade
    calls: list[int] = []

    def flaky(cfg: Config, rev: str) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        real(cfg, rev)

    monkeypatch.setattr(command, "upgrade", flaky)
    return calls


def test_a_transient_failure_keeps_a_healthy_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _head_db_with_a_user(tmp_path)
    _fail_first_upgrade(monkeypatch)

    prepare_database()

    assert _user_kept()


def test_a_failed_stamp_reread_raises_without_a_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _head_db_with_a_user(tmp_path)
    upgrades = _fail_first_upgrade(monkeypatch)
    real = MigrationContext.get_current_revision
    rereads: list[int] = []

    def unreachable(self: MigrationContext) -> str | None:
        # Only the reread after the failed upgrade loses the connection.
        if upgrades:
            rereads.append(1)
        if len(rereads) == 1:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        return real(self)

    monkeypatch.setattr(MigrationContext, "get_current_revision", unreachable)

    with pytest.raises(OperationalError):
        prepare_database()

    assert _user_kept()


def test_a_concurrent_preparer_keeps_the_rebuilt_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    run_migrations()
    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))
    settings_override(
        mode="server",
        app={"data_dir": str(tmp_path)},
        infra={"db_reset_on_drift": True},
    )
    real = MigrationContext.get_current_revision
    reads: list[int] = []

    def other_preparer_wins(self: MigrationContext) -> str | None:
        # The first read is the upgrade's own, the second the stamp read after
        # the drift check. Before it returns, the other preparer rebuilds the
        # schema and a record is committed to it.
        reads.append(1)
        if len(reads) == 2:
            engine = get_engine()
            migrations._reset_and_migrate(engine, real(self), "other preparer")
            with new_session() as db:
                db.add(User(username="keep-me"))
                db.commit()
        return real(self)

    monkeypatch.setattr(MigrationContext, "get_current_revision", other_preparer_wins)

    prepare_database()

    assert _user_kept()


def test_a_second_preparer_waits_for_the_first(db_engine: Engine) -> None:
    if db_engine.dialect.name != "postgresql":
        pytest.skip("SQLite serializes writers on its file lock")
    run_migrations()
    done = threading.Event()
    with db_engine.connect() as holder:
        holder.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": int(SweepLock.PREPARE)}
        )
        thread = threading.Thread(target=lambda: (prepare_database(), done.set()))
        thread.start()
        assert not done.wait(1)  # blocked on the first preparer's lock
        holder.execute(
            text("SELECT pg_advisory_unlock(:key)"), {"key": int(SweepLock.PREPARE)}
        )
        thread.join(30)
    assert done.is_set()


def test_prepare_database_raises_when_the_upgrade_fails_by_default(
    tmp_path: Path,
) -> None:
    _unstamp_head_db(tmp_path)
    settings_override(mode="server", app={"data_dir": str(tmp_path)})

    with pytest.raises(Exception):  # noqa: PT011
        prepare_database()

    assert _stamp(get_engine()) is None


def test_prepare_database_refuses_a_drifted_known_revision_by_default(
    tmp_path: Path,
) -> None:
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    run_migrations()
    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))
    settings_override(mode="server", app={"data_dir": str(tmp_path)})

    with pytest.raises(SchemaDriftError) as excinfo:
        prepare_database()

    assert "users.stray" in str(excinfo.value)


def test_prepare_database_creates_a_missing_dir_and_migrates_to_head(
    tmp_path,
) -> None:
    data_dir = tmp_path / "x" / "data"
    settings_override(mode="local", app={"data_dir": str(data_dir)})

    prepare_database()

    assert data_dir.is_dir()
    assert "users" in inspect(get_engine()).get_table_names()
    verify_schema(get_engine())


def _point_settings_at(tmp_path) -> None:
    """Local mode on a fresh sqlite under tmp_path, as the lifespan tests do."""
    settings_override(mode="local", app={"data_dir": str(tmp_path)})


def test_startup_refuses_a_drifted_database(
    tmp_path,
) -> None:
    """Entering the lifespan over a drifted sqlite raises before serving."""
    _point_settings_at(tmp_path)

    run_migrations()

    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))

    with pytest.raises(SchemaDriftError):
        with TestClient(create_app(worker_factory=IdleWorker)):
            pass


def test_startup_creates_a_missing_data_dir(tmp_path) -> None:
    data_dir = tmp_path / "missing" / "data"
    _point_settings_at(data_dir)

    with TestClient(
        create_app(worker_factory=IdleWorker), base_url=LOCAL_BASE_URL
    ) as client:
        body = client.get("/health").json()
        assert body["checks"]["database"]["status"] == "healthy"

    assert data_dir.is_dir()


def test_startup_boots_over_a_clean_database(
    tmp_path,
) -> None:
    _point_settings_at(tmp_path)

    with TestClient(
        create_app(worker_factory=IdleWorker), base_url=LOCAL_BASE_URL
    ) as client:
        # IdleWorker runs no serve loops, so overall status never reads healthy here.
        body = client.get("/health").json()
        assert body["checks"]["database"]["status"] == "healthy"

    # ensure_system_user runs in this same boot, and leaves it with zero projects.
    with new_session() as db:
        system = db.scalar(select(User).where(User.username == "system"))
        assert system is not None
        owned = db.scalar(
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(
                ProjectMember.user_id == system.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        )
        assert owned is None


def test_local_boot_makes_data_dir_and_database_private(tmp_path: Path) -> None:
    data_dir = tmp_path / "d"
    settings_override(mode="local", app={"data_dir": str(data_dir)})
    prepare_database()
    assert (data_dir.stat().st_mode & 0o777) == 0o700
    assert ((data_dir / "pypsa-app.db").stat().st_mode & 0o777) == 0o600


def test_local_boot_tightens_an_existing_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "d"
    data_dir.mkdir()
    data_dir.chmod(0o755)
    settings_override(mode="local", app={"data_dir": str(data_dir)})
    prepare_database()
    assert (data_dir.stat().st_mode & 0o777) == 0o700


def test_a_database_stamped_with_the_retired_chain_is_refused(
    db_engine: Engine,
) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0092'"))

    with pytest.raises(SchemaDriftError, match="0092"):
        run_migrations()


def test_reset_on_drift_rebuilds_a_database_holding_a_retired_table(
    db_engine: Engine,
) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("CREATE TABLE feedback (id INTEGER PRIMARY KEY)"))
        conn.execute(text("UPDATE alembic_version SET version_num = '0086'"))
    settings_override(mode="server", infra={"db_reset_on_drift": True})

    run_migrations()

    verify_schema(db_engine)  # the reset leaves no retired table behind


def test_an_interrupted_reset_keeps_the_stamp(db_engine: Engine) -> None:
    # SQLite autocommits each DROP, so the stamp must go last: a reset cut off
    # midway still shows the unknown revision and the next boot resets again.
    if db_engine.dialect.name != "sqlite":
        pytest.skip("Postgres drops the schema in one transaction")
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0086'"))
    settings_override(mode="server", infra={"db_reset_on_drift": True})

    def interrupt_orm_drop(
        _conn: object, _cursor: object, statement: str, *_: object
    ) -> None:
        # Cut the reset off at its first ORM table, past any stamp dropped early.
        drop = statement.lstrip().upper()
        if drop.startswith("DROP TABLE") and "ALEMBIC_VERSION" not in drop:
            raise KeyboardInterrupt

    event.listen(Engine, "before_cursor_execute", interrupt_orm_drop)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_migrations()
    finally:
        event.remove(Engine, "before_cursor_execute", interrupt_orm_drop)

    assert "alembic_version" in inspect(db_engine).get_table_names()
