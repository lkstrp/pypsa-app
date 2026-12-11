from pathlib import Path

from alembic import command
from sqlalchemy import inspect

from pypsa_app.backend import migrations
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.migrations import prepare_database
from tests.support.settings import settings_override


def test_a_database_upgraded_with_the_released_0086_still_boots(
    tmp_path: Path,
) -> None:
    """A deployed database keeps what the released 0086 created until boot drops it."""
    settings_override(mode="local", data_dir=str(tmp_path))
    command.upgrade(migrations._config(), "0092")
    inspector = inspect(get_engine())
    assert "fills" in inspector.get_table_names()
    assert "pull" in {c["name"] for c in inspector.get_columns("runs")}

    prepare_database()

    inspector = inspect(get_engine())
    assert "fills" not in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("runs")}
    assert not columns & {"pull", "skipped_paths"}


def test_0093_downgrade_and_upgrade_round_trip(tmp_path: Path) -> None:
    settings_override(mode="local", data_dir=str(tmp_path))
    config = migrations._config()
    command.upgrade(config, "head")
    command.downgrade(config, "0092")
    assert "fills" in inspect(get_engine()).get_table_names()
    command.upgrade(config, "head")

    prepare_database()
