"""Sorting and paging, which every list endpoint shares.

sort_dir used to be dropped unless sort_by came with it, so `?sort_dir=asc`
alone was served descending with no error. The bounds matter too: a negative
offset is clamped by SQLite and rejected by postgres, and both are supported.
"""

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.listing import apply_pagination, list_meta
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.schemas.common import PaginationParams

SORTABLE = {"created_at", "username"}


@pytest.fixture
def db(engine_db: Session) -> Session:
    for name in ("carol", "alice", "bob"):
        engine_db.add(
            User(username=name, role=UserRole.MEMBER, status=UserStatus.ACTIVE)
        )
    engine_db.commit()
    return engine_db


def usernames(db: Session, params: PaginationParams) -> list[str]:
    query, _ = apply_pagination(
        select(User), User, params, session=db, allowed_sort_fields=SORTABLE
    )
    return [u.username for u in db.scalars(query)]


@pytest.mark.parametrize(
    ("params", "order_by"),
    [
        # A lone sort_dir used to be served descending, silently.
        ({"sort_dir": "asc"}, "ORDER BY users.created_at ASC"),
        # No sort at all is the endpoint default, newest first.
        ({}, "ORDER BY users.created_at DESC"),
    ],
    ids=["sort-dir-alone-is-honoured", "no-sort-uses-the-endpoint-default"],
)
def test_the_default_sort_column_follows_the_direction(
    db: Session, params: dict, order_by: str
) -> None:
    """Asserted on the SQL, as one-second timestamp resolution lets rows tie."""
    query, _ = apply_pagination(
        select(User),
        User,
        PaginationParams(**params),
        session=db,
        allowed_sort_fields=SORTABLE,
    )

    assert order_by in str(query)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"sort_by": "username"}, ["alice", "bob", "carol", "system"]),
        (
            {"sort_by": "username", "sort_dir": "desc"},
            ["system", "carol", "bob", "alice"],
        ),
    ],
    ids=["no-direction-ascends", "explicit-desc"],
)
def test_a_named_column_sorts_in_its_direction(
    db: Session, params: dict, expected: list[str]
) -> None:
    assert usernames(db, PaginationParams(**params)) == expected


def test_unsortable_column_is_refused(db: Session) -> None:
    with pytest.raises(UnprocessableError) as raised:
        usernames(db, PaginationParams(sort_by="email"))

    assert raised.value.status_code == 422


def test_total_counts_every_row_not_just_the_page(db: Session) -> None:
    _, total = apply_pagination(
        select(User),
        User,
        PaginationParams(limit=2),
        session=db,
        allowed_sort_fields=SORTABLE,
    )
    assert total == 4


def test_offset_and_limit_select_a_window(db: Session) -> None:
    page = usernames(db, PaginationParams(sort_by="username", offset=1, limit=2))
    assert page == ["bob", "carol"]


@pytest.mark.parametrize(
    "kwargs",
    [{"offset": -1}, {"limit": 0}, {"limit": 501}],
    ids=["negative-offset", "zero-limit", "limit-over-cap"],
)
def test_out_of_range_paging_is_rejected(kwargs: dict) -> None:
    """Rejected here, so the two supported databases cannot disagree about it."""
    with pytest.raises(ValidationError):
        PaginationParams(**kwargs)


def test_list_meta_reports_the_page_and_the_whole(db: Session) -> None:
    meta = list_meta(42, PaginationParams(offset=10, limit=5), count=5)

    assert meta == {"total": 42, "offset": 10, "limit": 5, "count": 5}


def test_pagination_does_not_care_which_model(db: Session) -> None:
    """Guards the generic contract: the model is a parameter, not a hardcode."""
    params = PaginationParams(sort_by="username", limit=1)
    query, total = apply_pagination(
        select(User).where(User.username != "system"),
        User,
        params,
        session=db,
        allowed_sort_fields=SORTABLE,
    )
    assert total == 3
    assert [u.username for u in db.scalars(query)] == ["alice"]


def test_paging_over_tied_sort_values_visits_every_row(engine_db: Session) -> None:
    """Postgres orders tied rows freely per query unless a unique key breaks ties."""
    for i in range(60):
        engine_db.add(
            User(username=f"tie{i}", role=UserRole.MEMBER, status=UserStatus.ACTIVE)
        )
    engine_db.commit()
    tied = select(User).where(User.username.startswith("tie"))

    seen = []
    for offset in range(60):
        query, _ = apply_pagination(
            tied,
            User,
            PaginationParams(sort_by="role", offset=offset, limit=1),
            session=engine_db,
            allowed_sort_fields={"role"},
        )
        seen += [u.id for u in engine_db.scalars(query)]

    assert len(seen) == 60
    assert len(set(seen)) == 60


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_id_breaks_ties_in_the_sort_direction(db: Session, direction: str) -> None:
    query, _ = apply_pagination(
        select(User),
        User,
        PaginationParams(sort_by="role", sort_dir=direction),
        session=db,
        allowed_sort_fields={"role"},
    )
    d = direction.upper()
    assert f"ORDER BY users.role {d}, users.id {d}" in str(query)
