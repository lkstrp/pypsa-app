"""Project listing: the member page and the admin page."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentSession, Run
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.services.documents import service
from pypsa_app.backend.services.projects.listing import (
    list_all_projects_page,
    list_projects_page,
)
from tests.support.documents import add_report, compare_body
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    editor_access,
)

PAGE = FilteredListParams(sort_by="name", sort_dir="asc")


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.mark.parametrize(
    ("sharing", "names"),
    [(True, ["a-member", "b-visible"]), (False, ["a-member"])],
)
def test_member_page_lists_memberships_and_instance_visible_projects_by_sharing(
    db: Session, *, sharing: bool, names: list[str]
) -> None:
    me = add_user(db)
    other = add_user(db)
    add_member(db, add_project(db, other, name="a-member"), me)
    add_project(db, other, name="b-visible", instance_visible=True)
    add_project(db, other, name="c-hidden")
    settings_override(auth={"sharing_instance_visible_enabled": sharing})

    page = list_projects_page(db, me, PAGE)

    assert [p.name for p in page.data] == names
    assert page.meta.total == len(names)
    assert [p.effective_role for p in page.data][1:] == ["viewer"] * (len(names) - 1)


def test_member_page_paginates(db: Session) -> None:
    me = add_user(db)
    add_project(db, me, name="alpha")
    add_project(db, me, name="beta")

    page = list_projects_page(db, me, FilteredListParams(limit=1, sort_by="name"))

    assert page.meta.total == 2
    assert page.meta.count == 1


def test_admin_page_counts_members_runs_reports_and_sessions(
    db: Session,
) -> None:
    owner = add_user(db)
    project = add_project(db, owner, name="busy")
    add_member(db, project, add_user(db))
    add_project(db, owner, name="empty")
    db.add_all(
        [
            Run(id=uuid.uuid4(), project_id=project.id, workflow="wf"),
            Run(id=uuid.uuid4(), project_id=project.id, workflow="wf"),
            AgentSession(project_id=project.id, user_id=owner.id),
        ]
    )
    db.commit()
    add_report(db, project)
    service.create(db, editor_access(project), "chart", "c", compare_body())

    page = list_all_projects_page(db, PAGE)

    busy, empty = page.data
    assert (busy.name, empty.name) == ("busy", "empty")
    assert (busy.member_count, busy.run_count) == (2, 2)
    assert (busy.report_count, busy.session_count) == (1, 1)
    assert [o.id for o in busy.owners] == [owner.id]
    assert (empty.member_count, empty.run_count) == (1, 0)
    assert admin_user(db).id not in [o.id for o in busy.owners]
