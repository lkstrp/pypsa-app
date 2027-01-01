"""Unit tests for the users service: list/stats/create/role/approve/reset/
disable/enable/delete.

Calls the service functions directly against the `db` world's migrated
session (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/backend/api/routes/test_admin_user_routes.py and
tests/backend/api/routes/test_admin_authorization.py.
"""

import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import event, insert, select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import verify_password
from pypsa_app.backend.database import new_session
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
    Wallet,
)
from pypsa_app.backend.schemas.auth import UserCreate
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.documents import service as documents
from tests.support.agent_monitors import add_session
from tests.support.documents import compare_body
from tests.support.mail import outbox
from tests.support.settings import settings_override
from tests.support.sign_ins import is_signed_in, sign_in
from tests.support.users import (
    GOOD_PASSWORD,
    add_admin,
    add_alice,
    add_member,
    add_project,
    add_user,
    admin_user,
    editor_access,
    lose_username_race,
    signup_credits,
)


def _params(filter_q: str | None = None) -> FilteredListParams:
    return FilteredListParams(filter_q=filter_q)


def _disable_the_seeded_admin(db: Session) -> None:
    admin_user(db).status = UserStatus.DISABLED
    db.commit()


# --- list_users_page ----------------------------------------------------------


def test_the_users_page_filters_by_role_and_status(db: Session) -> None:
    add_user(db, username="boss", role=UserRole.ADMIN)
    add_user(db, username="late", status=UserStatus.PENDING)
    add_alice(db)

    for field, value, expected in (
        ("role", "admin", {"system", "boss"}),
        ("status", "pending", {"late"}),
    ):
        node = f'{{"type": "in", "field": "{field}", "values": ["{value}"]}}'
        page = users_service.list_users_page(db, _params(node))
        assert {u.username for u in page.data} == expected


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


def test_create_user_refuses_a_taken_name_or_email(db: Session) -> None:
    actor = admin_user(db)
    add_user(db, username="taken", email="taken@example.com", password=GOOD_PASSWORD)
    name, email = "Username already taken", "Email already taken"
    expected = {
        ("taken", "other@example.com"): name,
        ("TAKEN", "other@example.com"): name,
        ("Taken", "other@example.com"): name,
        (" taken ", "other@example.com"): name,
        ("fresh", "taken@example.com"): email,
    }
    refused = {}

    for username, address in expected:
        body = UserCreate(username=username, password=GOOD_PASSWORD, email=address)
        try:
            users_service.create_user(db, body, actor=actor)
        except ConflictError as exc:
            refused[username, address] = exc.detail

    assert refused == expected


def test_create_user_without_an_address_leaves_it_unconfirmed(db: Session) -> None:
    user = users_service.create_user(
        db,
        UserCreate(username="nomail", password=GOOD_PASSWORD),
        actor=admin_user(db),
    )

    assert user.email_confirmed is False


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
    assert user.email_confirmed is True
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


def test_create_user_gives_the_signup_credit_once(db: Session) -> None:
    settings_override(mode="server", billing={"enabled": True, "signup_credit": 10})

    user = users_service.create_user(
        db,
        UserCreate(username="alice", password=GOOD_PASSWORD),
        actor=admin_user(db),
    )

    assert signup_credits(db) == [(user.id, 10_000_000)]


def test_create_user_losing_its_name_in_a_race_leaves_no_credit(db: Session) -> None:
    settings_override(mode="server", billing={"enabled": True, "signup_credit": 10})
    actor = admin_user(db)
    lose_username_race(db, "alice")

    with pytest.raises(ConflictError) as exc_info:
        users_service.create_user(
            db, UserCreate(username="alice", password=GOOD_PASSWORD), actor=actor
        )

    assert exc_info.value.detail == "Username or email already taken"
    assert signup_credits(db) == []


# --- update_role ------------------------------------------------------------


def test_update_role_demoting_the_sole_admin_raises_409(db: Session) -> None:
    admin = admin_user(db)
    other = add_alice(db)

    with pytest.raises(ConflictError) as exc_info:
        users_service.update_role(db, admin, UserRole.MEMBER, actor=other)

    assert exc_info.value.detail == "Cannot demote the last admin"
    db.refresh(admin)
    assert admin.role == UserRole.ADMIN


def test_update_role_demoting_an_admin_with_a_spare_succeeds(db: Session) -> None:
    admin = add_admin(db)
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
    db.refresh(admin)
    assert admin.role == UserRole.ADMIN


# --- the last admin who can sign in ------------------------------------------


def _demote(db: Session, user: User, actor: User) -> None:
    users_service.update_role(db, user, UserRole.MEMBER, actor=actor)


def _disable(db: Session, user: User, actor: User) -> None:
    users_service.disable_user(db, user, actor=actor)


def _delete(db: Session, user: User, actor: User) -> None:
    users_service.delete_user(db, user, actor=actor)


_REMOVALS = pytest.mark.parametrize(
    ("remove", "sentence"),
    [
        (_demote, "Cannot demote the last admin"),
        (_disable, "Cannot disable the last admin"),
        (_delete, "Cannot delete the last admin"),
    ],
    ids=["demote", "disable", "delete"],
)


@_REMOVALS
def test_a_disabled_admin_does_not_stand_in_for_the_last_active_one(
    db: Session, remove: Callable[[Session, User, User], None], sentence: str
) -> None:
    _disable_the_seeded_admin(db)
    active = add_admin(db, "active")
    disabled = add_admin(db, "disabled")
    disabled.status = UserStatus.DISABLED
    db.commit()

    with pytest.raises(ConflictError) as exc_info:
        remove(db, active, add_alice(db))

    assert exc_info.value.detail == sentence
    db.rollback()
    db.expire_all()
    row = db.get_one(User, active.id)
    assert (row.role, row.status) == (UserRole.ADMIN, UserStatus.ACTIVE)


@pytest.mark.parametrize("remove", [_demote, _delete], ids=["demote", "delete"])
def test_a_disabled_admin_can_be_removed(
    db: Session, remove: Callable[[Session, User, User], None]
) -> None:
    _disable_the_seeded_admin(db)
    active = add_admin(db, "active")
    disabled = add_admin(db, "disabled")
    disabled.status = UserStatus.DISABLED
    db.commit()
    disabled_id = disabled.id

    remove(db, disabled, active)

    db.expire_all()
    row = db.get(User, disabled_id)
    assert row is None or row.role == UserRole.MEMBER


@_REMOVALS
def test_an_admin_without_a_way_to_sign_in_does_not_stand_in(
    db: Session, remove: Callable[[Session, User, User], None], sentence: str
) -> None:
    """The seeded ``system`` admin is active but has no password."""
    real = add_admin(db, "real")

    with pytest.raises(ConflictError) as exc_info:
        remove(db, real, admin_user(db))

    assert exc_info.value.detail == sentence


# --- approve_user -------------------------------------------------------------


def test_approve_user_on_non_pending_raises_422(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)

    with pytest.raises(UnprocessableError):
        users_service.approve_user(db, user, actor=admin)


def test_approving_a_user_queues_a_notice_only_when_it_can_be_sent(
    db: Session,
) -> None:
    admin = admin_user(db)
    for name, smtp_host, email in (
        ("smtp-off", None, "off@example.com"),
        ("no-email", "smtp.test", None),
        ("waiter", "smtp.test", "w@example.com"),
    ):
        assert outbox(db) == ([], []), name
        settings_override(mode="server", auth={"smtp_host": smtp_host})
        user = add_user(
            db,
            username=name,
            status=UserStatus.PENDING,
            email=email,
            password=GOOD_PASSWORD,
        )

        approved = users_service.approve_user(db, user, actor=admin)

        assert approved.status == UserStatus.ACTIVE
        assert approved.role == UserRole.MEMBER

    emails, jobs = outbox(db)
    assert [(e.template, e.ref_id) for e in emails] == [
        (EmailTemplate.ACCOUNT_APPROVED, user.id)
    ]
    assert [(j.ref_id, j.done_at) for j in jobs] == [(emails[0].id, None)]


# --- reset_password -------------------------------------------------------------


def _failing_commit() -> None:
    raise OSError("commit failed")


def test_reset_password_changes_the_hash_and_ends_every_sign_in(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    secrets = [sign_in(user.id), sign_in(user.id)]

    users_service.reset_password(db, user, "brand-new-secret", actor=admin)

    assert verify_password("brand-new-secret", user.password_hash)
    assert not any(is_signed_in(secret) for secret in secrets)


def test_reset_password_changes_nothing_when_the_commit_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    secret = sign_in(user.id)

    with monkeypatch.context() as patched:
        patched.setattr(db, "commit", _failing_commit)
        with pytest.raises(OSError, match="commit failed"):
            users_service.reset_password(db, user, "brand-new-secret", actor=admin)
    db.rollback()

    assert verify_password(GOOD_PASSWORD, user.password_hash)
    assert is_signed_in(secret)


def test_reset_password_of_a_user_deleted_meanwhile_is_404(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    with new_session() as other:
        other.delete(other.get_one(User, user.id))
        other.commit()

    with pytest.raises(NotFoundError, match="User not found"):
        users_service.reset_password(db, user, "brand-new-secret", actor=admin)


# --- disable_user / enable_user ----------------------------------------------


def test_disable_user_sole_admin_raises_409(db: Session) -> None:
    admin = admin_user(db)
    other = add_alice(db)

    with pytest.raises(ConflictError) as exc_info:
        users_service.disable_user(db, admin, actor=other)

    assert exc_info.value.detail == "Cannot disable the last admin"
    db.refresh(admin)
    assert admin.status == UserStatus.ACTIVE


def test_disable_user_self_raises_422(db: Session) -> None:
    add_admin(db)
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


def test_disable_user_ends_every_sign_in_for_good(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    secret = sign_in(user.id)

    disabled = users_service.disable_user(db, user, actor=admin)

    assert disabled.status == UserStatus.DISABLED
    assert not is_signed_in(secret)
    users_service.enable_user(db, user, actor=admin)
    assert not is_signed_in(secret)


def test_disable_user_changes_nothing_when_the_commit_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    secret = sign_in(user.id)

    with monkeypatch.context() as patched:
        patched.setattr(db, "commit", _failing_commit)
        with pytest.raises(OSError, match="commit failed"):
            users_service.disable_user(db, user, actor=admin)
    db.rollback()

    assert user.status == UserStatus.ACTIVE
    assert is_signed_in(secret)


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


_USED = "User has usage history and cannot be deleted"
_CREDIT_KINDS = [LedgerKind.SIGNUP, LedgerKind.TOPUP, LedgerKind.GRANT]


def _ledger(db: Session) -> list[tuple[LedgerKind, int]]:
    rows = db.execute(select(LedgerEntry.kind, LedgerEntry.amount))
    return sorted((kind, amount) for kind, amount in rows)


@pytest.mark.parametrize(
    "rows",
    [
        [(LedgerKind.USAGE, -100)],
        [(LedgerKind.SIGNUP, 100), (LedgerKind.USAGE, -100)],
        [(LedgerKind.USAGE, 0)],
        [(LedgerKind.PURCHASE, 100)],
    ],
    ids=["usage", "credit-and-usage", "usage-priced-at-zero", "purchase"],
)
def test_delete_user_with_more_than_credit_is_409_and_the_rows_survive(
    db: Session, rows: list[tuple[LedgerKind, int]]
) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    user_id = user.id
    db.add_all(LedgerEntry(user_id=user_id, kind=k, amount=a) for k, a in rows)
    db.commit()

    with pytest.raises(ConflictError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.detail == _USED
    db.expire_all()
    assert _ledger(db) == rows
    assert db.get(User, user_id) is not None


def test_delete_user_takes_unused_credit_and_the_wallet_along(db: Session) -> None:
    admin = admin_user(db)
    user, other = add_alice(db), add_user(db)
    user_id = user.id
    db.add(Wallet(user_id=user_id))
    db.add_all(LedgerEntry(user_id=user_id, kind=k, amount=100) for k in _CREDIT_KINDS)
    db.add(LedgerEntry(user_id=other.id, kind=LedgerKind.GRANT, amount=7))
    db.commit()

    users_service.delete_user(db, user, actor=admin)

    db.expire_all()
    assert db.get(User, user_id) is None
    assert _ledger(db) == [(LedgerKind.GRANT, 7)]
    assert db.scalars(select(Wallet)).all() == []


def test_delete_user_is_409_when_usage_arrives_after_the_check(db: Session) -> None:
    admin = admin_user(db)
    user = add_alice(db)
    user_id = user.id
    db.add(LedgerEntry(user_id=user_id, kind=LedgerKind.SIGNUP, amount=100))
    db.commit()

    # The user row is deleted by the next flush, after every check has passed.
    @event.listens_for(db, "before_flush", once=True)
    def _use(session: Session, *_: object) -> None:
        session.execute(
            insert(LedgerEntry).values(
                user_id=user_id, kind=LedgerKind.USAGE, amount=-1
            )
        )

    with pytest.raises(ConflictError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.detail == _USED
    db.expire_all()
    assert db.get(User, user_id) is not None
    assert _ledger(db) == [(LedgerKind.SIGNUP, 100)]


def test_signing_up_again_after_an_unused_account_gives_one_credit(
    db: Session,
) -> None:
    settings_override(mode="server", billing={"enabled": True, "signup_credit": 10})
    admin = admin_user(db)
    body = UserCreate(
        username="alice", password=GOOD_PASSWORD, email="alice@example.com"
    )
    first = users_service.create_user(db, body, actor=admin)
    users_service.delete_user(db, first, actor=admin)

    second = users_service.create_user(db, body, actor=admin)

    assert signup_credits(db) == [(second.id, 10_000_000)]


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
