"""Unit tests for the users service: list/stats/create/role/approve/reset/
disable/enable/delete.

Calls the service functions directly against the `db` world's migrated
session (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/backend/api/routes/test_admin_user_routes.py and
tests/backend/api/routes/test_admin_authorization.py.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import verify_password
from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMessage,
    Document,
    EmailTemplate,
    LedgerEntry,
    LedgerKind,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.auth import UserCreate
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.documents import service as documents
from tests.support.agent_monitors import add_session
from tests.support.documents import compare_body
from tests.support.mail import outbox
from tests.support.settings import settings_override
from tests.support.users import (
    GOOD_PASSWORD,
    add_alice,
    add_member,
    add_project,
    add_user,
    admin_user,
    editor_access,
)


def _params(filter_q: str | None = None) -> FilteredListParams:
    return FilteredListParams(filter_q=filter_q)


# --- list_users_page ----------------------------------------------------------


def test_list_users_page_returns_all_users_with_correct_total(db: Session) -> None:
    add_alice(db)
    add_user(db, username="bob", email="bob@example.com", password=GOOD_PASSWORD)

    result = users_service.list_users_page(db, _params())

    assert result.meta.total == 3  # system + alice + bob
    assert {u.username for u in result.data} == {"system", "alice", "bob"}


@pytest.mark.parametrize(
    ("extra", "field", "value", "expected"),
    [
        ({"role": UserRole.ADMIN}, "role", "admin", {"system", "other"}),
        ({"status": UserStatus.PENDING}, "status", "pending", {"other"}),
    ],
)
def test_list_users_page_filter_narrows(
    db: Session, extra: dict, field: str, value: str, expected: set[str]
) -> None:
    add_user(
        db, username="other", email="o@example.com", password=GOOD_PASSWORD, **extra
    )
    add_alice(db)

    result = users_service.list_users_page(
        db, _params(f'{{"type": "in", "field": "{field}", "values": ["{value}"]}}')
    )

    assert {u.username for u in result.data} == expected


def test_list_users_page_text_search_matches_username_and_email(db: Session) -> None:
    add_user(
        db, username="alice", email="alice@findme.example.com", password=GOOD_PASSWORD
    )
    add_user(db, username="findme-bob", email="bob@example.com", password=GOOD_PASSWORD)
    add_user(db, username="carol", email="carol@example.com", password=GOOD_PASSWORD)

    result = users_service.list_users_page(
        db, _params('{"type": "text", "value": "findme"}')
    )

    assert {u.username for u in result.data} == {"alice", "findme-bob"}


# --- create_user ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("username", "email", "detail"),
    [
        ("taken", "other@example.com", "Username already taken"),
        ("fresh", "taken@example.com", "Email already taken"),
    ],
)
def test_create_user_duplicate_is_409(
    db: Session, username: str, email: str, detail: str
) -> None:
    actor = admin_user(db)
    add_user(db, username="taken", email="taken@example.com", password=GOOD_PASSWORD)

    with pytest.raises(ConflictError) as exc_info:
        users_service.create_user(
            db,
            UserCreate(username=username, password=GOOD_PASSWORD, email=email),
            actor=actor,
        )

    assert exc_info.value.detail == detail


def test_create_user_succeeds_as_an_active_member_with_zero_projects(
    db: Session,
) -> None:
    actor = admin_user(db)

    user = users_service.create_user(
        db,
        UserCreate(username="alice", password=GOOD_PASSWORD, email="alice@example.com"),
        actor=actor,
    )

    assert user.role == UserRole.MEMBER
    assert user.status == UserStatus.ACTIVE
    assert verify_password(GOOD_PASSWORD, user.password_hash)
    owned = db.scalar(
        select(Project)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(
            ProjectMember.user_id == user.id,
            ProjectMember.role == ProjectRole.OWNER,
        )
    )
    assert owned is None


# --- update_role ------------------------------------------------------------


def test_update_role_demoting_the_sole_admin_raises_409(db: Session) -> None:
    admin = admin_user(db)
    other = add_alice(db)

    with pytest.raises(ConflictError) as exc_info:
        users_service.update_role(db, admin, UserRole.MEMBER, actor=other)

    assert exc_info.value.detail == "Cannot demote the last admin"


def test_update_role_demoting_an_admin_with_a_spare_succeeds(db: Session) -> None:
    admin = admin_user(db)
    other_admin = add_user(
        db,
        username="root2",
        role=UserRole.ADMIN,
        email="r2@example.com",
        password=GOOD_PASSWORD,
    )

    updated = users_service.update_role(db, other_admin, UserRole.MEMBER, actor=admin)

    assert updated.role == UserRole.MEMBER


def test_update_role_actor_demoting_self_raises_422(db: Session) -> None:
    admin = admin_user(db)
    add_user(
        db,
        username="root2",
        role=UserRole.ADMIN,
        email="r2@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(UnprocessableError) as exc_info:
        users_service.update_role(db, admin, UserRole.MEMBER, actor=admin)

    assert exc_info.value.detail == "Cannot remove your own admin role"


# --- approve_user -------------------------------------------------------------


def test_approve_user_on_non_pending_raises_422(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)

    with pytest.raises(UnprocessableError):
        users_service.approve_user(db, user, actor=admin)


@pytest.mark.parametrize(
    ("smtp_host", "email", "queued"),
    [
        ("smtp.test", "w@example.com", True),
        (None, "w@example.com", False),
        ("smtp.test", None, False),
    ],
    ids=["queued", "smtp-off", "no-email"],
)
def test_approve_user_sets_active_and_commits_a_notice_only_when_it_can_be_sent(
    db: Session, smtp_host: str | None, email: str | None, *, queued: bool
) -> None:
    settings_override(mode="server", auth={"smtp_host": smtp_host})
    admin = admin_user(db)
    user = add_user(
        db,
        username="waiter",
        status=UserStatus.PENDING,
        email=email,
        password=GOOD_PASSWORD,
    )

    approved = users_service.approve_user(db, user, actor=admin)

    assert approved.status == UserStatus.ACTIVE
    assert approved.role == UserRole.MEMBER
    emails, jobs = outbox(db)
    if not queued:
        assert (emails, jobs) == ([], [])
        return
    assert [(e.template, e.ref_id) for e in emails] == [
        (EmailTemplate.ACCOUNT_APPROVED, user.id)
    ]
    assert [(j.ref_id, j.done_at) for j in jobs] == [(emails[0].id, None)]


# --- reset_password -------------------------------------------------------------


def test_reset_password_changes_hash_and_revokes_sessions(
    db: Session, fake_session_store
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    old_hash = user.password_hash
    session_id = fake_session_store.create_session(user.id)

    users_service.reset_password(db, user, "brand-new-secret", actor=admin)

    assert user.password_hash != old_hash
    assert verify_password("brand-new-secret", user.password_hash)
    assert fake_session_store.get_user_id(session_id) is None


def test_reset_password_commits_despite_a_transient_store_error(
    db: Session, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = admin_user(db)
    user = add_alice(db)

    def _raise(*args: object, **kwargs: object) -> int:
        raise OSError

    monkeypatch.setattr(fake_session_store, "delete_user_sessions", _raise)

    users_service.reset_password(db, user, "brand-new-secret", actor=admin)

    db.refresh(user)
    assert verify_password("brand-new-secret", user.password_hash)


# --- disable_user / enable_user ----------------------------------------------


def test_disable_user_sole_admin_raises_409(db: Session) -> None:
    admin = admin_user(db)
    other = add_alice(db)

    with pytest.raises(ConflictError) as exc_info:
        users_service.disable_user(db, admin, actor=other)

    assert exc_info.value.detail == "Cannot disable the last admin"


def test_disable_user_self_raises_422(db: Session) -> None:
    admin_user(db)
    other_admin = add_user(
        db,
        username="root2",
        role=UserRole.ADMIN,
        email="r2@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(UnprocessableError) as exc_info:
        users_service.disable_user(db, other_admin, actor=other_admin)

    assert exc_info.value.detail == "Cannot disable your own account"


def test_disable_user_sets_disabled_and_revokes_sessions(
    db: Session, fake_session_store
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    session_id = fake_session_store.create_session(user.id)

    disabled = users_service.disable_user(db, user, actor=admin)

    assert disabled.status == UserStatus.DISABLED
    assert fake_session_store.get_user_id(session_id) is None


def test_enable_user_on_non_disabled_raises_422(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)

    with pytest.raises(UnprocessableError):
        users_service.enable_user(db, user, actor=admin)


def test_enable_user_from_disabled_returns_to_active_with_role_unchanged(
    db: Session,
) -> None:
    admin = admin_user(db)
    user = add_user(
        db,
        username="alice",
        role=UserRole.ADMIN,
        status=UserStatus.DISABLED,
        email="a@e.com",
        password=GOOD_PASSWORD,
    )

    enabled = users_service.enable_user(db, user, actor=admin)

    assert enabled.status == UserStatus.ACTIVE
    assert enabled.role == UserRole.ADMIN


# --- delete_user -------------------------------------------------------------


def test_delete_user_self_raises_422(db: Session) -> None:
    admin = admin_user(db)

    with pytest.raises(UnprocessableError) as exc_info:
        users_service.delete_user(db, admin, actor=admin)

    assert exc_info.value.detail == "Cannot delete yourself"


def test_delete_user_removes_row_and_reports_it(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    user_id = user.id

    result = users_service.delete_user(db, user, actor=admin)

    assert result.message == "User alice deleted successfully"
    assert db.get(User, user_id) is None


def test_delete_user_with_ledger_rows_is_409_and_the_row_survives(
    db: Session,
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    entry = LedgerEntry(user_id=user.id, kind=LedgerKind.GRANT, amount=100)
    db.add(entry)
    db.commit()
    entry_id, user_id = entry.id, user.id

    with pytest.raises(ConflictError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.detail == "User has usage history and cannot be deleted"
    assert db.get(LedgerEntry, entry_id) is not None
    assert db.get(User, user_id) is not None


def test_delete_user_without_ledger_rows_nulls_their_runs_user_id(
    db: Session,
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    project = add_project(db, admin)
    run = Run(id=uuid.uuid4(), project_id=project.id, user_id=user.id, workflow="wf")
    db.add(run)
    db.commit()
    run_id = run.id

    users_service.delete_user(db, user, actor=admin)

    db.expire_all()
    assert db.get(Run, run_id).user_id is None


def test_delete_user_sole_owner_of_two_projects_is_409_with_the_count(
    db: Session,
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    one = add_project(db, user, name="one")
    two = add_project(db, user, name="two")

    with pytest.raises(ConflictError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.detail == "User still owns 2 project(s)"
    # The refusal happens before the delete touches any project row.
    assert db.get(Project, one.id) is not None
    assert db.get(Project, two.id) is not None


def test_delete_user_who_co_owns_a_project_succeeds_and_the_project_survives(
    db: Session,
) -> None:
    """Ownership lives only in ``project_members`` now, so a second OWNER row
    is all it takes to keep the project out of the refusal count.

    The deleted user's own membership row disappears too, but only the DB's
    ON DELETE CASCADE carries that (no ORM relationship does).
    """
    admin = admin_user(db)
    user = add_alice(db)
    project = add_project(db, user, name="shared")
    add_member(db, project, admin, ProjectRole.OWNER)
    user_id, admin_id, project_id = user.id, admin.id, project.id

    result = users_service.delete_user(
        db,
        db.get(User, user_id),
        actor=db.get(User, admin_id),
    )

    assert result.message == "User alice deleted successfully"
    assert db.get(Project, project_id) is not None
    assert (
        db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        is None
    )


def test_get_user_or_raise_returns_row(db: Session) -> None:
    user = add_alice(db)

    assert users_service.get_user_or_raise(db, user.id) is user


def test_get_user_or_raise_unknown_id_is_404(db: Session) -> None:
    with pytest.raises(NotFoundError) as exc_info:
        users_service.get_user_or_raise(db, uuid.uuid4())

    assert exc_info.value.detail == "User not found"


def test_delete_user_takes_the_unlisted_charts_of_their_chats(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    project = add_project(db, admin)
    add_member(db, project, user, ProjectRole.EDITOR)
    db.refresh(project)
    access = editor_access(project, user)

    def chart(*, listed: bool) -> uuid.UUID:
        session = add_session(db, user, project)
        message = AgentMessage(session_id=session.id, role="assistant", parts={})
        db.add(message)
        db.commit()
        return documents.create(
            db,
            access,
            "chart",
            "C",
            compare_body(),
            message_id=message.id,
            listed=listed,
        ).id

    unlisted = [chart(listed=False), chart(listed=False)]
    listed = chart(listed=True)

    users_service.delete_user(db, user, actor=admin)

    db.expire_all()
    assert [db.get(Document, i) for i in unlisted] == [None, None]
    assert db.get(Document, listed) is not None
