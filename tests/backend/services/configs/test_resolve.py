"""Resolution of drafts and revisions against the workflow default."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Config
from pypsa_app.backend.services.configs import resolve
from pypsa_app.backend.services.configs.resolve import (
    resolve_draft,
    resolve_revision,
    workflow_default,
)
from tests.support.configs import add_revision, set_change

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

SHA = "a" * 40
OLD_SHA = "b" * 40
DEFAULT = "solving:\n  solver: gurobi\ncountries: [DE, FR]\n"


def _project(db: Session):
    from pypsa_app.backend.models import Project

    project = Project(name="p", workflow_sha=SHA)
    db.add(project)
    db.flush()
    return project


def _config(db: Session, project, name: str, base=None) -> Config:
    config = Config(project_id=project.id, name=name, based_on_config_id=base)
    db.add(config)
    db.flush()
    return config


def test_workflow_default_reads_the_first_candidate_present(
    db: Session, files: dict
) -> None:
    project = _project(db)
    files[(SHA, "config.default.yaml")] = DEFAULT
    path, mapping = workflow_default(project, SHA)
    assert path == "config.default.yaml"
    assert mapping["countries"] == ["DE", "FR"]


def test_absent_default_resolves_to_an_empty_mapping(db: Session, files: dict) -> None:
    project = _project(db)
    assert workflow_default(project, SHA) == (None, {})
    config = _config(db, project, "c")
    config.draft = [set_change("a", 1)]
    res = resolve_draft(db, config)
    assert res.default_path is None
    assert res.base == {}
    assert res.resolved == {"a": 1}


def test_draft_on_the_default_resolves_at_the_project_sha(
    db: Session, files: dict
) -> None:
    project = _project(db)
    files[(SHA, "config.default.yaml")] = DEFAULT
    config = _config(db, project, "c")
    config.draft = [set_change("solving.solver", "glpk")]
    res = resolve_draft(db, config)
    assert res.sha == SHA
    assert res.base["solving"]["solver"] == "gurobi"
    assert res.resolved["solving"]["solver"] == "glpk"


def test_two_level_chain_resolves_against_the_base_pinned_revision(
    db: Session, files: dict
) -> None:
    project = _project(db)
    files[(OLD_SHA, "config.default.yaml")] = DEFAULT
    files[(SHA, "config.default.yaml")] = "solving:\n  solver: cbc\n"
    root = _config(db, project, "root")
    root_rev = add_revision(db, root, [set_change("countries", ["BE"])], sha=OLD_SHA)
    # A later draft edit on the root must not leak into the child.
    root.draft = [set_change("countries", ["NL"])]
    child = _config(db, project, "child", base=root.id)
    child.draft = [set_change("solving.solver", "glpk")]
    child_rev = add_revision(
        db, child, [set_change("solving.solver", "glpk")], base=root_rev, sha=OLD_SHA
    )

    draft = resolve_draft(db, child)
    assert draft.base["countries"] == ["BE"]
    assert draft.resolved == {"solving": {"solver": "glpk"}, "countries": ["BE"]}

    pinned = resolve_revision(db, child_rev)
    assert pinned.sha == OLD_SHA
    assert pinned.base["countries"] == ["BE"]
    assert pinned.resolved["solving"]["solver"] == "glpk"


def test_cycle_in_the_chain_is_refused(db: Session, files: dict) -> None:
    project = _project(db)
    a = _config(db, project, "a")
    b = _config(db, project, "b", base=a.id)
    a.based_on_config_id = b.id
    db.flush()
    add_revision(db, a, [])
    add_revision(db, b, [])
    with pytest.raises(UnprocessableError):
        resolve_draft(db, a)


def test_the_overlay_folds_the_chain_without_the_default(
    db: Session, files: dict
) -> None:
    files[(SHA, "config/config.default.yaml")] = "a: 1\nb: {c: 2}\n"
    project = _project(db)
    base_config = _config(db, project, "base")
    child_config = _config(db, project, "child", base=base_config.id)
    base = add_revision(db, base_config, [set_change("b.c", 3), set_change("d", [1])])
    child = add_revision(
        db,
        child_config,
        [
            set_change("e", "on"),
            {"path": "d", "op": "unset"},
            {"path": "z", "op": "unset"},
        ],
        base=base,
    )

    # An unset returns to the base layer's value; at the root, to the default.
    assert resolve.revision_overlay(db, child) == {"b": {"c": 3}, "d": [1], "e": "on"}


def test_the_draft_overlay_folds_over_the_base_newest_revision_without_the_default(
    db: Session, files: dict
) -> None:
    files[(SHA, "config/config.default.yaml")] = "a: 1\nb: {c: 2}\n"
    project = _project(db)
    base_config = _config(db, project, "base")
    child = _config(db, project, "child", base=base_config.id)
    add_revision(db, base_config, [set_change("b.c", 3)])
    child.draft = [set_change("e", "on")]

    assert resolve.draft_overlay(db, child) == {"b": {"c": 3}, "e": "on"}

    child.based_on_config_id = None
    assert resolve.draft_overlay(db, child) == {"e": "on"}


def test_the_overlays_keep_the_int_keys_of_the_default(
    db: Session, files: dict
) -> None:
    files[(SHA, "config/config.default.yaml")] = "a: {2030: 1, 2040: 1}\n"
    project = _project(db)
    base_config = _config(db, project, "base")
    child = _config(db, project, "child", base=base_config.id)
    base = add_revision(db, base_config, [set_change("a.2030", 2)])
    child.draft = [set_change("a.2040", 3)]

    assert resolve.revision_overlay(db, base) == {"a": {2030: 2}}
    assert resolve.draft_overlay(db, child) == {"a": {2030: 2, 2040: 3}}
    child.based_on_config_id = None
    assert resolve.draft_overlay(db, child) == {"a": {2040: 3}}


def test_a_child_resolves_over_the_default_at_its_own_sha(
    db: Session, files: dict
) -> None:
    files[(OLD_SHA, "config.default.yaml")] = "solver: gurobi\n"
    files[(SHA, "config.default.yaml")] = "solver: cbc\n"
    project = _project(db)
    root = _config(db, project, "root")
    root_rev = add_revision(db, root, [], sha=OLD_SHA)
    root.draft = [set_change("countries", ["BE"])]
    child = _config(db, project, "child", base=root.id)
    child_rev = add_revision(db, child, [], base=root_rev, sha=SHA)

    pinned = resolve_revision(db, child_rev)
    assert pinned.sha == SHA
    assert pinned.resolved["solver"] == "cbc"
    # A draft on the child resolves over the default at the project's sha too.
    assert resolve_draft(db, child).resolved["solver"] == "cbc"
