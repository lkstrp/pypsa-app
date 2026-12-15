"""A run's config, read from the revision it pinned."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Config, ConfigRevision, Project, Run
from pypsa_app.backend.services.configs import read
from tests.support.configs import add_revision, set_change

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

SHA = "a" * 40
DEFAULT = "solving:\n  solver: gurobi\ncountries: [DE, FR]\n"


@pytest.fixture(autouse=True)
def default_file(files: dict[tuple[str, str], str]) -> None:
    files[(SHA, "config.default.yaml")] = DEFAULT


def _revision(
    db: Session, project: Project, name: str, change_set: list, base=None
) -> ConfigRevision:
    config = Config(
        project_id=project.id,
        name=name,
        based_on_config_id=base.config_id if base else None,
    )
    db.add(config)
    db.flush()
    return add_revision(db, config, change_set, base=base)


@pytest.fixture
def project(db: Session) -> Project:
    row = Project(name="p", workflow_sha=SHA)
    db.add(row)
    db.flush()
    return row


def test_text_is_the_folded_yaml_of_the_pinned_revision(
    db: Session, project: Project
) -> None:
    revision = _revision(db, project, "c", [set_change("solving.solver", "glpk")])
    run = Run(config_revision_id=revision.id)

    assert read.run_config_text(db, run) == (
        "solving:\n  solver: glpk\ncountries:\n- DE\n- FR\n"
    )


def test_text_404s_without_a_revision(db: Session) -> None:
    with pytest.raises(NotFoundError, match="no config revision"):
        read.run_config_text(db, Run())


def test_deviations_are_the_leaves_against_the_default(
    db: Session, project: Project
) -> None:
    revision = _revision(
        db,
        project,
        "mine",
        [set_change("solving.solver", "glpk"), set_change("countries", ["DE"])],
    )
    run = Run(config_revision_id=revision.id, configfile="mine")

    res = read.run_config_deviations(db, run)

    assert res.base_sha == SHA
    assert res.configfile == "mine"
    assert res.default_config_path == "config.default.yaml"
    by_path = {d.path: d for d in res.deviations}
    assert set(by_path) == {"solving.solver", "countries"}
    assert by_path["solving.solver"].default == "gurobi"
    assert by_path["solving.solver"].current == "glpk"


def test_a_config_based_config_reports_against_its_base_revision(
    db: Session, project: Project
) -> None:
    base = _revision(db, project, "base", [set_change("countries", ["BE"])])
    child = _revision(
        db, project, "child", [set_change("solving.solver", "glpk")], base=base
    )

    res = read.run_config_deviations(db, Run(config_revision_id=child.id))

    assert [d.path for d in res.deviations] == ["solving.solver"]


def test_deviations_without_a_default_have_an_empty_path(
    db: Session, project: Project
) -> None:
    project.workflow_sha = "b" * 40
    revision = _revision(db, project, "c", [set_change("a", 1)])
    revision.workflow_sha = "b" * 40

    res = read.run_config_deviations(db, Run(config_revision_id=revision.id))

    assert res.default_config_path == ""
    assert [d.path for d in res.deviations] == ["a"]


def test_deviations_404_without_a_revision(db: Session) -> None:
    with pytest.raises(NotFoundError, match="no config revision"):
        read.run_config_deviations(db, Run())
