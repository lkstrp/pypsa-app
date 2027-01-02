"""Unit tests for compute_deviations.

compute_deviations emits only the leaves where the merged tree deviates from
the stock default, as dotted paths.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import OutputLimitError, UnprocessableError
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.runs.config_deviations import (
    compute_deviations,
    run_config_deviations,
)
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.git import git
from tests.support.study import local_git_repo

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.mark.parametrize(
    ("default", "user", "expected"),
    [
        pytest.param(
            "solving:\n  solver:\n    name: gurobi\n    threads: 4\n",
            "solving:\n  solver:\n    name: glpk\n",
            [("solving.solver.name", "gurobi", "glpk")],
            id="nested-override-is-one-dotted-deviation",
        ),
        pytest.param(
            "countries: [DE, FR]\n",
            "countries: [DE, FR, BE]\n",
            [("countries", ["DE", "FR"], ["DE", "FR", "BE"])],
            id="list-is-replaced-as-single-deviation",
        ),
        pytest.param(
            "a: 1\n",
            "a: 1\nb: 2\n",
            [("b", None, 2)],
            id="key-absent-from-defaults-has-none-default",
        ),
        pytest.param(
            "a: 1\n",
            "a: 1\nextra:\n  deep:\n    value: 7\n",
            [("extra.deep.value", None, 7)],
            id="new-nested-subtree-emits-leaf",
        ),
        pytest.param(
            "solving:\n  solver:\n    name: gurobi\n    options: default\n"
            "  mem_mb: 1000\n",
            "solving:\n  solver:\n    name: glpk\n",
            [("solving.solver.name", "gurobi", "glpk")],
            id="partial-nesting-keeps-sibling-defaults",
        ),
        pytest.param(
            "solving:\n  solver:\n    name: gurobi\ncountries: [DE]\n",
            "solving:\n  solver:\n    name: gurobi\ncountries: [DE]\n",
            [],
            id="identical-configs-have-no-deviations",
        ),
        pytest.param(
            "lines:\n  types:\n    220.: a\n    380.: b\n",
            "lines:\n  types:\n    220.: a\n    380.: b\n",
            [],
            id="float-keys-unchanged-have-no-deviations",
        ),
        pytest.param(
            "costs:\n  co2:\n    2030: 100\n",
            "costs:\n  co2:\n    2030: 120\n",
            [("costs.co2.2030", 100, 120)],
            id="int-key-is-dotted-as-text",
        ),
        pytest.param(
            "lines:\n  types:\n    220.: a\n",
            "lines:\n  types:\n    220.: b\n",
            [("lines.types.220.0", "a", "b")],
            id="float-key-is-dotted-as-text",
        ),
    ],
)
def test_compute_deviations_emits_only_dotted_leaf_deviations(
    default: str, user: str, expected: list
) -> None:
    deviations = compute_deviations(default, user)
    assert [(d.path, d.default, d.current) for d in deviations] == expected


def test_empty_yaml_is_treated_as_empty_mapping() -> None:
    assert compute_deviations("", "") == []
    deviations = compute_deviations("", "a: 1\n")
    assert len(deviations) == 1
    assert deviations[0].path == "a"
    assert deviations[0].default is None
    assert deviations[0].current == 1


def test_unparseable_yaml_raises_config_parse_error() -> None:
    with pytest.raises(UnprocessableError):
        compute_deviations("a: [1, 2", "a: 1\n")


def test_non_mapping_top_level_raises_config_parse_error() -> None:
    with pytest.raises(UnprocessableError, match="config must be a YAML mapping"):
        compute_deviations("- just\n- a\n- list\n", "a: 1\n")


def test_an_oversized_default_config_is_refused(db: Session, tmp_path: Path) -> None:
    project = Project(name="huge", workflow_url="https://example.invalid/w.git")
    db.add(project)
    db.flush()
    root = project_dir(project)
    shutil.copytree(local_git_repo(tmp_path), root)
    default = root / "config" / "config.default.yaml"
    default.write_text("#" * (16 * 1024**2 + 1))
    git("commit", "-am", "a huge default", cwd=root)
    project.workflow_sha = git("rev-parse", "HEAD", cwd=root)
    run = Run(
        project=project,
        workflow=project.workflow_url,
        config_snapshot="a: 1\n",
        status=RunStatus.COMPLETED,
    )

    with pytest.raises(OutputLimitError) as refused:
        run_config_deviations(run)

    assert refused.value.status_code == 422
    assert refused.value.detail == "git printed more than 16777216 bytes"
