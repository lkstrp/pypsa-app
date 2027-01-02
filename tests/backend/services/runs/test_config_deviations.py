"""Unit tests for compute_deviations.

compute_deviations emits only the leaves where the merged tree deviates from
the stock default, as dotted paths.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from boundedyaml import MAX_YAML_BYTES
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.runs.config_deviations import compute_deviations
from tests.support.git import git
from tests.support.study import local_git_repo, registered_project
from tests.support.users import admin_user
from tests.support.yaml_bombs import YAML_BOMBS

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

DEFAULT_CONFIG = "config/config.default.yaml"
STOCK_CONFIG = (
    Path(__file__).resolve().parents[4]
    / "workflows/pypsa-eur/config/config.default.yaml"
)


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


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


@pytest.mark.parametrize("side", ["snapshot", "default"])
@pytest.mark.parametrize("bomb", YAML_BOMBS)
def test_the_deviations_route_refuses_a_bomb(
    app: FastAPI, db: Session, tmp_path: Path, bomb: str, side: str
) -> None:
    repo = local_git_repo(tmp_path)
    project = registered_project(db, admin_user(db), repo)
    if side == "default":
        (repo / DEFAULT_CONFIG).write_text(YAML_BOMBS[bomb])
        git("commit", "-am", "bomb", cwd=repo)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow=project.path,
        configfile=DEFAULT_CONFIG,
        config_snapshot=YAML_BOMBS[bomb] if side == "snapshot" else "a: 1\n",
        user_head_sha=git("rev-parse", "HEAD", cwd=repo),
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/config/deviations")

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert detail.startswith("invalid YAML: ")
    # The rule, not the file's text or a bare error type.
    assert " YAML " in detail.removeprefix("invalid YAML: ")


def test_an_oversized_default_is_refused_before_it_is_read(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    repo = local_git_repo(tmp_path)
    project = registered_project(db, admin_user(db), repo)
    (repo / DEFAULT_CONFIG).write_text("#" * (MAX_YAML_BYTES + 1))
    git("commit", "-am", "large", cwd=repo)
    # Git can still tell the size of a truncated object, but not read it.
    sha = git("rev-parse", f"HEAD:{DEFAULT_CONFIG}", cwd=repo)
    blob = repo / ".git" / "objects" / sha[:2] / sha[2:]
    data = blob.read_bytes()
    blob.unlink()
    blob.write_bytes(data[: len(data) // 2])
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow=project.path,
        configfile=DEFAULT_CONFIG,
        config_snapshot="a: 1\n",
        user_head_sha=git("rev-parse", "HEAD", cwd=repo),
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/config/deviations")

    assert res.status_code == 422, res.text
    assert "the YAML is too large" in res.json()["detail"]


def test_a_parse_error_does_not_quote_the_file() -> None:
    with pytest.raises(UnprocessableError) as exc:
        compute_deviations("", "password: hunter2: x\n")

    assert exc.value.detail == "invalid YAML: ScannerError"


def test_one_long_key_above_many_leaves_is_refused() -> None:
    leaves = ", ".join(f"k{i}: 0" for i in range(200))
    config = f"? {'x' * 10_000}\n: {{{leaves}}}\n"

    with pytest.raises(UnprocessableError, match="too long"):
        compute_deviations("", config)


@pytest.mark.fork
def test_the_stock_config_lists_only_what_a_small_override_changes() -> None:
    if not STOCK_CONFIG.exists():
        pytest.skip("no fork checkout; run make deps")
    stock = STOCK_CONFIG.read_text()

    found = compute_deviations(stock, "solving:\n  solver:\n    name: highs\n")

    assert [(d.path, d.current) for d in found] == [("solving.solver.name", "highs")]
