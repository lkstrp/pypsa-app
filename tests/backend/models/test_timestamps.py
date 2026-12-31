"""Every stored time is naive UTC from the app, whatever zone the database uses."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import DateTime, event, select, text
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, User
from pypsa_app.backend.models.base import Base, utcnow
from tests.support.users import admin_user
from tests.support.workdir import add_live_run


def _use_tokyo_time(dbapi_connection: Any, _record: Any) -> None:
    with dbapi_connection.cursor() as cursor:
        cursor.execute("SET TIME ZONE 'Asia/Tokyo'")
    # The pool rolls back, which would undo the setting.
    dbapi_connection.commit()


@pytest.fixture
def tokyo_db(engine_db: Session) -> Iterator[Session]:
    """A session on a Postgres whose connections all run nine hours ahead of UTC."""
    engine = engine_db.get_bind()
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite has no session time zone")
    engine_db.close()
    event.listen(engine, "connect", _use_tokyo_time)
    engine.dispose()
    try:
        with new_session() as db:
            assert db.scalar(text("SHOW TimeZone")) == "Asia/Tokyo"
            yield db
    finally:
        event.remove(engine, "connect", _use_tokyo_time)
        engine.dispose()


def test_the_last_login_is_utc_on_a_database_in_another_zone(tokyo_db: Session) -> None:
    user = admin_user(tokyo_db)

    before = utcnow()
    user.update_last_login()
    tokyo_db.commit()
    after = utcnow()

    stored = tokyo_db.scalar(select(User.last_login).where(User.id == user.id))
    assert before <= stored <= after


def test_a_run_is_created_in_utc_on_a_database_in_another_zone(
    tokyo_db: Session,
) -> None:
    project = Project(name="p")
    tokyo_db.add(project)
    tokyo_db.commit()

    before = utcnow()
    run = add_live_run(tokyo_db, project)
    after = utcnow()

    stored = tokyo_db.scalar(select(Run.created_at).where(Run.id == run.id))
    assert before <= stored <= after


def test_no_time_column_is_stamped_by_the_database_or_carries_a_zone() -> None:
    # TIMESTAMP is a DateTime to SQLAlchemy.
    times = [
        column
        for table in Base.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, DateTime)
    ]
    assert times

    offenders = [
        str(column)
        for column in times
        if column.server_default is not None or column.type.timezone
    ]
    assert offenders == [], "time columns with a server default or a zone"
