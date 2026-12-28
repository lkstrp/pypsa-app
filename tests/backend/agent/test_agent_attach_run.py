"""`attach_run`: a registered run's files come into the project's checkout."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from pydantic_ai import ModelRetry
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import exec_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.models import Project, RunStatus, WorkdirWrite
from pypsa_app.backend.settings import settings
from tests.support.agent import run_context
from tests.support.knowledge import fixture_knowledge
from tests.support.workdir import add_live_run


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg: the instance's folder of
    registered runs exists only there."""
    return {"mode": "local"}


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


ALPHA_SOLVED = "results/alpha-base/networks/solved_2030.nc"


def _with_registered_run(deps: TurnDeps) -> Path:
    """Bind `deps` to the fixture tree and put its solved run into the instance."""
    deps.knowledge = fixture_knowledge("alpha")
    runs = settings.registered_runs_path
    assert runs is not None
    root = runs / "alpha"
    (root / ALPHA_SOLVED).parent.mkdir(parents=True)
    (root / ALPHA_SOLVED).write_bytes(b"abc")
    (root / "resources" / "alpha-base").mkdir(parents=True)
    (root / "resources" / "alpha-base" / "base.csv").write_text("s_nom\n1\n")
    return root


async def test_attach_run_brings_the_solved_file_and_the_input_files(
    engine_db: Session, deps: TurnDeps
) -> None:
    _with_registered_run(deps)

    attached = await exec_tools.attach_run(run_context(deps), "alpha-base")

    assert attached == {
        "run": "alpha-base",
        "networks": [],
        "unconverted": [ALPHA_SOLVED],
        "input_files": ["resources/alpha-base/base.csv"],
        "missing_inputs": ["data/*.geojson"],
        "already_there": [],
        "config_file": "config/reference/alpha-base.yaml",
    }
    assert (_project_path(deps) / ALPHA_SOLVED).read_bytes() == b"abc"
    config = _project_path(deps) / "config/reference/alpha-base.yaml"
    assert yaml.safe_load(config.read_text()) == {"foresight": "myopic"}
    written = engine_db.scalars(select(WorkdirWrite)).one()
    assert written.message_id == deps.message_id


async def test_attach_run_reports_a_run_the_instance_does_not_hold(
    deps: TurnDeps,
) -> None:
    root = _with_registered_run(deps)
    (root / ALPHA_SOLVED).unlink()

    attached = await exec_tools.attach_run(run_context(deps), "alpha-base")

    assert "missing or not the run's file" in attached["error"]
    assert not (_project_path(deps) / "results").exists()


@pytest.mark.parametrize(
    ("run", "message"),
    [("alpha-variant", "is proposed"), ("no-such-run", "no-such-run")],
)
async def test_attach_run_refuses_a_run_that_is_not_solved(
    deps: TurnDeps, run: str, message: str
) -> None:
    _with_registered_run(deps)

    with pytest.raises(ModelRetry, match=message):
        await exec_tools.attach_run(run_context(deps), run)


async def test_attach_run_refuses_without_a_model(deps: TurnDeps) -> None:
    deps.knowledge = None

    with pytest.raises(ModelRetry, match="no model"):
        await exec_tools.attach_run(run_context(deps), "alpha-base")


async def test_attach_run_refuses_while_a_run_is_live(
    engine_db, deps: TurnDeps, project_row: Project
) -> None:
    _with_registered_run(deps)
    run = add_live_run(engine_db, project_row, RunStatus.RUNNING)

    attached = await exec_tools.attach_run(run_context(deps), "alpha-base")

    assert f"cancel_run({run.id})" in attached["error"]
    assert not (_project_path(deps) / "results").exists()


@pytest.mark.parametrize(
    "window",
    [None, [-10, 35, 30, 65], {"file": "data/w_{run}.csv"}],
    ids=["null", "bbox", "file"],
)
def test_input_patterns_read_a_window_file_only_from_a_mapping(window: object) -> None:
    file = SimpleNamespace(path="resources/{run}/base.csv", query={"window": window})
    knowledge = SimpleNamespace(input_files=lambda: [file])

    patterns = exec_tools._input_patterns(knowledge, "r1")

    extra = ["data/w_r1.csv"] if isinstance(window, dict) else []
    assert patterns == ["resources/r1/base.csv", *extra]
