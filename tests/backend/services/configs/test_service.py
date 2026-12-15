"""The config lifecycle: names, draft writes, revisions, deletes and role gates."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.models import Config, ConfigRevision, ProjectRole, Run
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.configs import service
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError
from tests.support.configs import set_change, unset_change
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

SHA = "a" * 40
DEFAULT = "solving:\n  solver: gurobi\ncountries: [DE, FR]\n"


@pytest.fixture
def nudge() -> MemoryJobNudge:
    instance = MemoryJobNudge()
    jobs_nudge.install(instance)
    return instance


@pytest.fixture
def user(db: Session) -> User:
    return add_user(db)


@pytest.fixture
def project(db: Session, user: User) -> Project:
    row = add_project(db, user)
    row.workflow_sha = SHA
    db.commit()
    return row


@pytest.fixture
def access(project: Project, user: User) -> Access:
    return Access(user, project, role=ProjectRole.EDITOR)


def _paths(config: Config) -> list[str]:
    return [e["path"] for e in config.draft]


def test_a_new_config_has_an_empty_draft(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "base", None)

    assert config.draft == []
    assert config.based_on_config_id is None
    assert config.created_by == access.user.id


def test_a_write_records_who_wrote_it(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)

    service.write_draft(db, access, config, [set_change("a.b", 1)], "assistant")

    entry = config.draft[0]
    assert (entry["path"], entry["op"], entry["value"]) == ("a.b", "set", 1)
    assert entry["author_kind"] == "assistant"
    assert entry["author_id"] == str(access.user.id)
    assert config.draft_version == 1


def test_a_later_write_to_a_descendant_keeps_the_ancestor(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)

    service.write_draft(db, access, config, [set_change("a", {"b": 1})], "user")
    service.write_draft(db, access, config, [set_change("a.b", 2)], "user")

    assert _paths(config) == ["a", "a.b"]


def test_a_write_to_an_ancestor_drops_the_descendants(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(
        db, access, config, [set_change("a.b", 1), set_change("a.c", 2)], "user"
    )
    service.write_draft(db, access, config, [set_change("x", 1)], "user")

    service.write_draft(db, access, config, [unset_change("a")], "user")

    assert _paths(config) == ["x", "a"]


def test_rewriting_a_path_moves_it_to_the_end(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(
        db, access, config, [set_change("a", 1), set_change("b", 2)], "user"
    )

    service.write_draft(db, access, config, [set_change("a", 3)], "user")

    assert [(e["path"], e["value"]) for e in config.draft] == [("b", 2), ("a", 3)]


def test_a_write_publishes_the_draft_signal(
    db: Session, access: Access, nudge: MemoryJobNudge
) -> None:
    config = service.create_config(db, access, "c", None)

    service.write_draft(db, access, config, [set_change("a", 1)], "user")

    assert nudge._config_pending == {config.id}


def test_a_refused_change_writes_nothing(
    db: Session, access: Access, nudge: MemoryJobNudge
) -> None:
    config = service.create_config(db, access, "c", None)

    with pytest.raises(UnprocessableError):
        service.write_draft(
            db, access, config, [set_change("a", 1), set_change("", 2)], "user"
        )

    assert config.draft == []
    assert nudge._config_pending == set()


@pytest.mark.parametrize(
    "name",
    ["", "x" * 101, "a/b", "bad\nname", "00000000-0000-0000-0000-000000000000", "\t"],
)
def test_invalid_names_are_refused(db: Session, access: Access, name: str) -> None:
    with pytest.raises(UnprocessableError):
        service.create_config(db, access, name, None)


def test_a_duplicate_name_is_refused(db: Session, access: Access) -> None:
    service.create_config(db, access, "c", None)

    with pytest.raises(ConflictError):
        service.create_config(db, access, "c", None)


def test_rename_applies_the_same_rules(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)
    service.create_config(db, access, "other", None)

    assert service.rename_config(db, access, config, "renamed").name == "renamed"
    with pytest.raises(UnprocessableError):
        service.rename_config(db, access, config, "a/b")
    with pytest.raises(ConflictError):
        service.rename_config(db, access, config, "other")


def test_a_base_without_a_revision_is_refused_by_name(
    db: Session, access: Access
) -> None:
    service.create_config(db, access, "base", None)

    with pytest.raises(UnprocessableError, match="base"):
        service.create_config(db, access, "child", "base")


def test_a_base_from_another_project_is_refused(
    db: Session, access: Access, files: dict
) -> None:
    other = add_project(db, add_user(db), name="other")
    other.workflow_sha = SHA
    db.commit()
    other_access = Access(access.user, other, role=ProjectRole.EDITOR)
    foreign = service.create_config(db, other_access, "foreign", None)
    service.cut_revision(db, other_access, foreign, None, "user")

    with pytest.raises(UnprocessableError):
        service.create_config(db, access, "child", str(foreign.id))


def test_a_config_can_be_found_by_id_or_name(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)

    assert service.find_config(db, access.project, str(config.id)) == config
    assert service.find_config(db, access.project, "c") == config
    with pytest.raises(NotFoundError):
        service.find_config(db, access.project, "missing")


def test_revisions_are_numbered_and_pin_the_sha(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(db, access, config, [set_change("a", 1)], "user")

    first = service.cut_revision(db, access, config, "one", "user")
    second = service.cut_revision(db, access, config, None, "assistant")

    assert (first.number, second.number) == (1, 2)
    assert first.note == "one"
    assert first.workflow_sha == SHA
    assert first.base_revision_id is None
    assert second.created_by_kind == "assistant"
    assert first.created_by == access.user.id


def test_a_child_revision_pins_the_base_s_newest_revision(
    db: Session, access: Access
) -> None:
    base = service.create_config(db, access, "base", None)
    service.cut_revision(db, access, base, None, "user")
    newest = service.cut_revision(db, access, base, None, "user")
    child = service.create_config(db, access, "child", "base")

    revision = service.cut_revision(db, access, child, None, "user")

    assert child.based_on_config_id == base.id
    assert revision.base_revision_id == newest.id


def test_cutting_without_a_workflow_is_refused(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)
    access.project.workflow_sha = None
    db.commit()

    with pytest.raises(WorkflowNotReadyError):
        service.cut_revision(db, access, config, None, "user")


def test_a_revision_does_not_change_after_later_draft_writes(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(db, access, config, [set_change("a", 1)], "user")
    revision = service.cut_revision(db, access, config, None, "user")

    service.write_draft(
        db, access, config, [set_change("a", 2), set_change("b", 3)], "user"
    )

    db.refresh(revision)
    assert [(e["path"], e["value"]) for e in revision.change_set] == [("a", 1)]


def test_an_unchanged_draft_reuses_the_newest_revision(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(db, access, config, [set_change("a", 1)], "user")

    first = service.revision_for_run(db, access, config, "user")
    again = service.revision_for_run(db, access, config, "user")

    assert again.id == first.id


def test_a_changed_draft_or_sha_cuts_a_new_revision(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(db, access, config, [set_change("a", 1)], "user")
    first = service.revision_for_run(db, access, config, "user")

    service.write_draft(db, access, config, [set_change("a", 2)], "user")
    second = service.revision_for_run(db, access, config, "user")
    access.project.workflow_sha = "b" * 40
    db.commit()
    third = service.revision_for_run(db, access, config, "user")

    assert len({first.id, second.id, third.id}) == 3
    assert third.number == 3


@pytest.mark.parametrize(("old", "new"), [(1, True), (0, False), (1, 1.0)])
def test_a_value_of_another_type_cuts_a_new_revision(
    db: Session, access: Access, old: object, new: object
) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(db, access, config, [set_change("a", old)], "user")
    first = service.revision_for_run(db, access, config, "user")

    service.write_draft(db, access, config, [set_change("a", new)], "user")
    second = service.revision_for_run(db, access, config, "user")

    assert second.id != first.id
    assert type(second.change_set[0]["value"]) is type(new)


def test_a_changed_base_revision_cuts_a_new_revision(
    db: Session, access: Access
) -> None:
    base = service.create_config(db, access, "base", None)
    service.cut_revision(db, access, base, None, "user")
    child = service.create_config(db, access, "child", "base")
    first = service.revision_for_run(db, access, child, "user")

    service.cut_revision(db, access, base, None, "user")
    second = service.revision_for_run(db, access, child, "user")

    assert second.id != first.id


def test_save_version_always_cuts_a_new_revision(db: Session, access: Access) -> None:
    config = service.create_config(db, access, "c", None)

    one = service.cut_revision(db, access, config, None, "user")
    two = service.cut_revision(db, access, config, None, "user")

    assert two.id != one.id


def test_revisions_list_and_resolve(db: Session, access: Access, files: dict) -> None:
    files[(SHA, "config/config.yaml")] = DEFAULT
    files[(SHA, "config/config.default.yaml")] = DEFAULT
    config = service.create_config(db, access, "c", None)
    service.write_draft(
        db, access, config, [set_change("solving.solver", "highs")], "user"
    )
    service.cut_revision(db, access, config, None, "user")

    listed = service.list_revisions(db, access, config)
    _revision, resolution = service.get_revision(db, access, config, 1)

    assert [r.number for r in listed] == [1]
    assert resolution.resolved["solving"]["solver"] == "highs"
    with pytest.raises(NotFoundError):
        service.get_revision(db, access, config, 9)


def test_get_config_resolves_only_with_a_workflow(
    db: Session, access: Access, files: dict
) -> None:
    files[(SHA, "config/config.yaml")] = DEFAULT
    files[(SHA, "config/config.default.yaml")] = DEFAULT
    config = service.create_config(db, access, "c", None)

    view = service.get_config(db, access, config)
    assert view.resolution is not None
    assert view.newest_revision is None

    access.project.workflow_sha = None
    db.commit()
    assert service.get_config(db, access, config).resolution is None


def test_list_configs_is_scoped_to_the_project(db: Session, access: Access) -> None:
    service.create_config(db, access, "b", None)
    service.create_config(db, access, "a", None)
    other = add_project(db, add_user(db), name="other")
    db.add(Config(project_id=other.id, name="x"))
    db.commit()

    assert [c.name for c in service.list_configs(db, access)] == ["a", "b"]


def test_delete_removes_the_config_and_its_revisions(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)
    service.cut_revision(db, access, config, None, "user")

    service.delete_config(db, access, config)

    assert db.get(Config, config.id) is None
    assert db.query(ConfigRevision).count() == 0


def test_a_config_pinned_by_a_run_cannot_be_deleted(
    db: Session, access: Access
) -> None:
    config = service.create_config(db, access, "c", None)
    revision = service.cut_revision(db, access, config, None, "user")
    db.add(
        Run(
            id=uuid.uuid4(),
            project_id=access.project.id,
            workflow="wf",
            config_revision_id=revision.id,
        )
    )
    db.commit()

    with pytest.raises(ConflictError):
        service.delete_config(db, access, config)


def test_a_config_others_are_based_on_cannot_be_deleted(
    db: Session, access: Access
) -> None:
    base = service.create_config(db, access, "base", None)
    service.cut_revision(db, access, base, None, "user")
    service.create_config(db, access, "child", "base")

    with pytest.raises(ConflictError):
        service.delete_config(db, access, base)


def test_replace_draft_swaps_the_whole_draft(
    db: Session, access: Access, nudge: MemoryJobNudge
) -> None:
    config = service.create_config(db, access, "c", None)
    service.write_draft(db, access, config, [set_change("a", 1)], "user")

    service.replace_draft(db, access, config, [set_change("b", 2)], "assistant")

    assert _paths(config) == ["b"]
    assert config.draft[0]["author_kind"] == "assistant"
    assert config.draft_version == 2


def test_viewers_read_but_cannot_write(
    db: Session, access: Access, files: dict
) -> None:
    config = service.create_config(db, access, "c", None)
    viewer = Access(access.user, access.project, role=ProjectRole.VIEWER)

    assert service.list_configs(db, viewer)
    assert service.get_config(db, viewer, config)
    assert service.list_revisions(db, viewer, config) == []
    for call in (
        lambda: service.create_config(db, viewer, "n", None),
        lambda: service.rename_config(db, viewer, config, "n"),
        lambda: service.delete_config(db, viewer, config),
        lambda: service.write_draft(db, viewer, config, [set_change("a", 1)], "user"),
        lambda: service.replace_draft(db, viewer, config, [], "user"),
        lambda: service.cut_revision(db, viewer, config, None, "user"),
        lambda: service.revision_for_run(db, viewer, config, "user"),
    ):
        with pytest.raises(ForbiddenError):
            call()


def test_no_role_cannot_read(db: Session, access: Access) -> None:
    nobody = Access(access.user, access.project, role=None)

    with pytest.raises(ForbiddenError):
        service.list_configs(db, nobody)
