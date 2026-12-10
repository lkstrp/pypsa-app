"""Alembic schema checks and the boot guard against drift.

The built-in pytest-alembic checks are re-exported so pytest collects them. The
rest exercises `pypsa_app.backend.migrations`: `verify_schema` against a live
database and the startup refusal `create_app` wires into its lifespan.
"""

import shutil
import uuid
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
from sqlalchemy import Engine, inspect, select, text

from pypsa_app.backend import migrations
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import (
    SchemaDriftError,
    prepare_database,
    run_migrations,
    verify_schema,
)
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    BoardEntry,
    EntryOrigin,
    MapDocument,
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.schemas.agent import AgentMessageParts
from pypsa_app.backend.schemas.maps import MapSpec
from pypsa_app.backend.services.maps.layers import validate_spec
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


def test_the_chain_is_rooted_at_0086() -> None:
    """Pins the root, so regenerating the chain fails CI."""
    assert _script().get_base() == "0086"


def test_a_database_at_the_root_upgrades_to_head(tmp_path: Path) -> None:
    settings_override(mode="local", data_dir=str(tmp_path))
    tmp_path.mkdir(exist_ok=True)
    base = _script().get_base()
    assert base is not None
    command.upgrade(migrations._config(), base)

    prepare_database()

    assert _stamp(get_engine()) == _current_head()
    verify_schema(get_engine())


def test_a_database_left_at_0086_by_the_previous_build_upgrades_to_head(
    tmp_path: Path,
) -> None:
    """0086 stays as released, so a deployed database gets the store-gc schema
    from 0089 instead of failing the drift guard."""
    settings_override(mode="local", data_dir=str(tmp_path))
    command.upgrade(migrations._config(), "0086")
    tables = set(inspect(get_engine()).get_table_names())
    assert {"store_gc_candidates", "store_pending_uploads"}.isdisjoint(tables)

    run_migrations()

    assert _stamp(get_engine()) == _current_head()
    verify_schema(get_engine())


_REVISION = """\
from alembic import op
import sqlalchemy as sa

revision = "{rev}"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
{upgrade}


def downgrade() -> None:
    pass
"""

_ADD_SCRATCH = """\
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("scratch", sa.Text(), nullable=True))"""

_DROP_SCRATCH = """\
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("scratch")"""


def _synthetic_ids() -> tuple[str, str]:
    """The two revision ids after the real head, for the synthetic chain."""
    n = int(_current_head())
    return f"{n + 1:04d}", f"{n + 2:04d}"


def _synthetic_chain(tmp_path: Path, upgrade_second: str) -> Path:
    """Copy the alembic dir, append a revision adding a users column and one
    after it, and return the copy. The second dropping the column keeps head
    on the ORM.
    """
    first, second = _synthetic_ids()
    alembic_dir = tmp_path / "alembic"
    shutil.copytree(
        _ALEMBIC_DIR, alembic_dir, ignore=shutil.ignore_patterns("__pycache__")
    )
    versions = alembic_dir / "versions"
    (versions / f"{first}_add_scratch.py").write_text(
        _REVISION.format(rev=first, down=_current_head(), upgrade=_ADD_SCRATCH)
    )
    (versions / f"{second}_drop_scratch.py").write_text(
        _REVISION.format(rev=second, down=first, upgrade=upgrade_second)
    )
    return alembic_dir


def test_a_chained_database_upgrades_to_head_keeping_its_rows(
    db_engine: Engine, tmp_path: Path
) -> None:
    first, second = _synthetic_ids()
    alembic_dir = _synthetic_chain(tmp_path, _DROP_SCRATCH)
    command.upgrade(migrations._config(alembic_dir), first)
    with new_session() as db:
        user = User(username="kept")
        project = Project(name="kept")
        db.add_all([user, project])
        db.flush()
        db.add(
            ProjectMember(
                project_id=project.id, user_id=user.id, role=ProjectRole.OWNER
            )
        )
        db.commit()

    run_migrations(alembic_dir)

    verify_schema(db_engine)
    assert _stamp(db_engine) == second
    with new_session() as db:
        assert db.scalar(select(User).where(User.username == "kept")) is not None
        assert db.scalar(select(Project).where(Project.name == "kept")) is not None
        # A batch copy of users with foreign keys on would cascade this away.
        assert db.scalars(select(ProjectMember)).all() != []


def test_a_failing_revision_stops_the_upgrade_at_the_previous_stamp(
    db_engine: Engine, tmp_path: Path
) -> None:
    first, _ = _synthetic_ids()
    alembic_dir = _synthetic_chain(
        tmp_path, '    raise RuntimeError("second is broken")'
    )
    command.upgrade(migrations._config(alembic_dir), first)

    with pytest.raises(RuntimeError, match="second is broken"):
        run_migrations(alembic_dir)

    assert _stamp(db_engine) == first


def test_verify_schema_passes_on_a_freshly_migrated_database(
    db_engine: Engine,
) -> None:
    run_migrations()

    verify_schema(db_engine)  # no raise


def test_the_revision_reproduces_the_study_tables_and_the_dropped_columns(
    db_engine: Engine,
) -> None:
    run_migrations()
    inspector = inspect(db_engine)

    def columns(table: str) -> set[str]:
        return {column["name"] for column in inspector.get_columns(table)}

    assert columns("studies") == {
        "id",
        "project_id",
        "session_id",
        "specs",
        "bundle",
        "created_at",
        "updated_at",
        "closed_at",
        "result_run_id",
        "review",
        "review_bundle_hash",
    }
    assert columns("study_runs") == {
        "run_id",
        "study_id",
        "bundle",
        "verify",
        "trigger",
        "submitted_at",
        "verdict",
        "findings",
        "cause",
        "settled_at",
        "review",
    }
    assert "study_id" in columns("runs")
    assert "kind" not in columns("runs")
    assert "study_closed_at" not in columns("agent_sessions")
    assert "bundle_run_verdicts" not in inspector.get_table_names()
    study_run_fks = {
        fk["referred_table"]: fk["options"].get("ondelete")
        for fk in inspector.get_foreign_keys("study_runs")
    }
    assert study_run_fks == {"runs": "CASCADE", "studies": "CASCADE"}
    run_fks = {
        fk["referred_table"]: fk["options"].get("ondelete")
        for fk in inspector.get_foreign_keys("runs")
    }
    assert run_fks["studies"] == "SET NULL"


def test_the_revision_reproduces_the_store_pointer_table_and_token_column(
    db_engine: Engine,
) -> None:
    run_migrations()
    inspector = inspect(db_engine)

    assert {c["name"] for c in inspector.get_columns("store_pointers")} == {
        "id",
        "tier",
        "key",
        "hash",
        "size",
        "producer_run_id",
        "created_at",
        "namespace",
        "snapshot_id",
        "mtime_ns",
        "mode",
        "last_used_at",
    }
    assert "store_token_hash" in {c["name"] for c in inspector.get_columns("runs")}
    unique = {
        i["name"]: tuple(i["column_names"])
        for i in inspector.get_indexes("store_pointers")
        if i["unique"]
    }
    assert unique == {
        "uq_store_pointers_cache_key": ("tier", "key"),
        "uq_store_pointers_snapshot_path": ("snapshot_id", "key"),
    }
    assert {
        fk["referred_table"]: fk["options"].get("ondelete")
        for fk in inspector.get_foreign_keys("store_pointers")
    } == {"runs": "SET NULL", "store_snapshots": "CASCADE"}
    assert {"store_snapshots", "store_publish_requests"} <= set(
        inspector.get_table_names()
    )


def test_a_fresh_upgrade_has_no_report_cell_or_report_run_table(
    db_engine: Engine,
) -> None:
    run_migrations()

    tables = set(inspect(db_engine).get_table_names())
    assert {"report_cells", "report_runs"}.isdisjoint(tables)
    assert "reports" in tables
    verify_schema(db_engine)  # no raise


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
    settings_override(mode="server", db_reset_on_drift=True)

    run_migrations()  # no raise: drops and rebuilds from scratch

    verify_schema(db_engine)  # clean schema, stray column gone


def test_prepare_database_creates_a_missing_dir_and_migrates_to_head(
    tmp_path,
) -> None:
    data_dir = tmp_path / "x" / "data"
    settings_override(mode="local", data_dir=str(data_dir))

    prepare_database()

    assert data_dir.is_dir()
    assert "users" in inspect(get_engine()).get_table_names()
    verify_schema(get_engine())


def _point_settings_at(tmp_path) -> None:
    """Local mode on a fresh sqlite under tmp_path, as the lifespan tests do."""
    settings_override(mode="local", data_dir=str(tmp_path))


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
    settings_override(mode="local", data_dir=str(data_dir))
    prepare_database()
    assert (data_dir.stat().st_mode & 0o777) == 0o700
    assert ((data_dir / "pypsa-app.db").stat().st_mode & 0o777) == 0o600


def test_local_boot_tightens_an_existing_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "d"
    data_dir.mkdir()
    data_dir.chmod(0o755)
    settings_override(mode="local", data_dir=str(data_dir))
    prepare_database()
    assert (data_dir.stat().st_mode & 0o777) == 0o700


def _map_entry(project_id: uuid.UUID, position: int, definition: dict) -> BoardEntry:
    return BoardEntry(
        project_id=project_id,
        scope_kind="map",
        scope_id="",
        position=position,
        definition=definition,
        origin=EntryOrigin.ADDED,
    )


def test_map_board_entries_become_one_map_document_per_project(
    db_engine: Engine,
) -> None:
    command.upgrade(migrations._config(), "0090")
    with new_session() as db:
        user = User(username="mapper")
        with_map = Project(name="with map")
        without = Project(name="without")
        db.add_all([user, with_map, without])
        db.flush()
        grid = {
            "source": "grid",
            "files": ["inputs/grid.nc"],
            "form": "cells",
            "query": {"variable": "t2m"},
        }
        capacity = {
            "source": "capacity_map",
            "networks": ["runs/a/n.nc"],
            "form": "capacity_map",
            "query": {},
        }
        db.add_all(
            [
                _map_entry(with_map.id, 1, capacity),
                _map_entry(with_map.id, 0, grid),
                _map_entry(with_map.id, 2, {"source": "table", "networks": ["x.nc"]}),
                BoardEntry(
                    project_id=with_map.id,
                    scope_kind="network",
                    scope_id="runs/a/n.nc",
                    position=0,
                    definition=capacity,
                    origin=EntryOrigin.ADDED,
                ),
            ]
        )
        session = AgentSession(user_id=user.id, project_id=with_map.id)
        db.add(session)
        db.flush()
        message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={
                "version": 1,
                "parts": [
                    {"type": "text", "text": "hi"},
                    {
                        "type": "chart-ref",
                        "project_id": str(with_map.id),
                        "scope_kind": "map",
                        "scope_id": "",
                        "entry_id": "e1",
                        "title": "Lines",
                    },
                ],
            },
        )
        db.add(message)
        db.commit()
        with_map_id, without_id, message_id = with_map.id, without.id, message.id

    run_migrations()

    verify_schema(db_engine)
    with new_session() as db:
        docs = db.scalars(select(MapDocument)).all()
        assert [(d.project_id, d.name) for d in docs] == [(with_map_id, "Map")]
        spec = MapSpec.model_validate(docs[0].spec)
        validate_spec(spec)
        assert [
            (layer.type, layer.source.kind, layer.source.path) for layer in spec.layers
        ] == [
            ("grid", "file", "inputs/grid.nc"),
            ("capacity_map", "network", "runs/a/n.nc"),
        ]
        assert spec.layers[0].params == {"form": "cells", "query": {"variable": "t2m"}}
        assert spec.layers[1].params == {"form": "capacity_map", "query": {}}
        assert len({layer.id for layer in spec.layers}) == 2
        assert (
            db.scalars(
                select(MapDocument).where(MapDocument.project_id == without_id)
            ).all()
            == []
        )
        entries = db.scalars(select(BoardEntry)).all()
        assert [e.scope_kind for e in entries] == ["network"]
        stored = db.get(AgentMessage, message_id)
        assert stored is not None
        parts = AgentMessageParts.model_validate(stored.parts).parts
        assert [p.type for p in parts] == ["text", "text"]


def test_0088_refuses_emails_that_differ_only_by_case(db_engine: Engine) -> None:
    command.upgrade(migrations._config(), "0087")
    with new_session() as db:
        db.add_all(
            [
                User(username="a", email="Alice@example.com"),
                User(username="b", email="alice@example.com"),
                User(username="c", email="bob@example.com"),
            ]
        )
        db.commit()

    with pytest.raises(RuntimeError, match="differ only by case") as excinfo:
        run_migrations()

    message = str(excinfo.value)
    assert "Alice@example.com" in message
    assert "alice@example.com" in message
    assert "bob@example.com" not in message
    assert _stamp(db_engine) == "0087"
