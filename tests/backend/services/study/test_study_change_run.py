"""A run started from the change stage is checked and linked to the open study."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from sqlalchemy import select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Run, StudyRun, utcnow
from pypsa_app.backend.workdir.paths import run_config_path
from tests.support.git import git
from tests.support.katalog import FakeKatalog, katalog, publish_reference  # noqa: F401
from tests.support.study import (
    STUDY_CONFIG,
    STUDY_CONFIG_FILE,
    STUDY_SOLVED,
    ScopedStudy,
    change_settings,
    nested_aliases,
)
from tests.support.workdir import put_file
from tests.support.yaml_bombs import YAML_BOMBS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


COMPOSED = "resources/mine/networks/composed_2050.nc"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return change_settings()


class _Setup(ScopedStudy):
    """A study at `node`, the change stage unless told otherwise."""

    def __init__(
        self,
        db: Session,
        tmp_path: Path,
        config: Any,
        *,
        profiled: bool = True,
        node: str = "study_change",
        closed: bool = False,
    ) -> None:
        super().__init__(db, tmp_path, config, profiled=profiled)
        if node != "study_scope":
            self.take(node)
        if closed:
            self.study.closed_at = utcnow()
            db.commit()

    def rows(self) -> tuple[list[Run], list[StudyRun]]:
        self.db.expire_all()
        return (
            list(self.db.scalars(select(Run))),
            list(self.db.scalars(select(StudyRun))),
        )


async def test_a_run_from_the_change_stage_is_linked_with_its_networks(
    db: Session, tmp_path: Path
) -> None:
    setup = _Setup(db, tmp_path, STUDY_CONFIG)

    run_id = await setup.start()

    (run,), (row,) = setup.rows()
    assert (row.run_id, row.study_id) == (run_id, setup.study.id)
    assert run.study_id == setup.study.id
    assert (row.bundle, row.review, row.trigger, row.verdict) == ({}, None, None, None)
    assert row.verify == [
        {"stage": "prepared", "path": COMPOSED},
        {"stage": "solved", "path": STUDY_SOLVED},
    ]
    assert run.configfile == STUDY_CONFIG_FILE
    assert run.snakemake_args == [
        "--",
        COMPOSED,
        STUDY_SOLVED,
        "cell_capacity_factors",
        "availability_rasters",
    ]
    assert run.record_snapshot is not None
    record = yaml.safe_load(run.record_snapshot)
    assert record["config_source"] == STUDY_CONFIG_FILE
    assert f"--configfile {run_config_path(run.id)} " in record["command"]


@pytest.mark.parametrize(
    ("solver", "expected"),
    [
        (None, {"name": "highs", "options": "highs-default"}),
        # `gurobi` as options is the checkout's own, so only the name is checked.
        ({"name": "cbc", "options": "gurobi"}, {"name": "cbc", "options": "gurobi"}),
    ],
    ids=["filled-in", "explicit"],
)
async def test_the_apps_solver_applies_where_the_study_names_none(
    db: Session,
    tmp_path: Path,
    solver: dict[str, str] | None,
    expected: dict[str, str],
) -> None:
    config = dict(STUDY_CONFIG)
    if solver is not None:
        config["solving"] = {"solver": solver}
    setup = _Setup(db, tmp_path, config)

    await setup.start()

    (run,), _ = setup.rows()
    assert run.config_snapshot is not None
    dispatched = yaml.safe_load(run.config_snapshot)
    assert dispatched["solving"]["solver"] == expected
    assert dispatched["run"] == {"name": "mine"}


async def test_the_keys_are_compared_with_the_named_reference_run(
    db: Session,
    tmp_path: Path,
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    publish_reference(katalog, tmp_path / "katalog")
    # `foresight` is no key of the checkout, only of the reference run's config.
    setup = _Setup(db, tmp_path, {**STUDY_CONFIG, "foresight": "myopic"})

    with pytest.raises(UnprocessableError, match="'foresight'"):
        await setup.start()
    await setup.start(reference="base")

    assert len(setup.rows()[1]) == 1


async def test_a_key_from_a_committed_edit_stays_valid_in_the_same_study(
    db: Session, tmp_path: Path
) -> None:
    setup = _Setup(db, tmp_path, {**STUDY_CONFIG, "solar": {"brand_new": 2}})
    assert setup.project.path is not None
    checkout = Path(setup.project.path)
    setup.study.workflow_base = git("rev-parse", "HEAD", cwd=checkout)
    db.commit()
    put_file(setup.project, "scripts/new.py", b"c['solar']['brand_new']\n")
    git("add", "scripts/new.py", cwd=checkout)
    git("commit", "-q", "-m", "edit", cwd=checkout)

    await setup.start()

    assert len(setup.rows()[1]) == 1


@pytest.mark.parametrize(
    ("reference", "run_name", "refusal"),
    [
        ("base", "base", "named like its reference 'base'"),
        ("nope", "mine", "reference 'nope': the Katalog does not list it"),
    ],
    ids=["run-name-taken", "unknown-reference"],
)
async def test_a_reference_the_run_cannot_start_from_is_refused(
    db: Session,
    tmp_path: Path,
    katalog: FakeKatalog,  # noqa: F811
    reference: str,
    run_name: str,
    refusal: str,
) -> None:
    publish_reference(katalog, tmp_path / "katalog")
    setup = _Setup(db, tmp_path, {**STUDY_CONFIG, "run": {"name": run_name}})

    with pytest.raises(UnprocessableError, match=refusal):
        await setup.start(reference=reference)

    assert setup.rows() == ([], [])


@pytest.mark.parametrize(
    ("config", "kwargs", "setup_kwargs", "refusal"),
    [
        (STUDY_CONFIG, {}, {"closed": True}, "no open study"),
        ({**STUDY_CONFIG, "typo": 1}, {}, {}, "'typo'"),
        (STUDY_CONFIG, {}, {"profiled": False}, "network target"),
        (
            STUDY_CONFIG,
            {"targets": ["solve_networks"]},
            {"profiled": False},
            "network target",
        ),
        (STUDY_CONFIG, {"snakemake_args": ["--config", "a=1"]}, {}, "--config"),
        (["a list"], {}, {}, "mapping"),
        ({"run": {"name": ["base", "high-gas"]}}, {}, {}, "one run per scenario"),
        (
            STUDY_CONFIG,
            {"configfile": "config/config.default.yaml"},
            {},
            "file of its own",
        ),
    ],
    ids=[
        "no-study",
        "unread-key",
        "unprofiled-no-targets",
        "unprofiled-rule-target",
        "config-override",
        "not-a-mapping",
        "scenario-list",
        "workflow-config",
    ],
)
async def test_a_refused_change_run_leaves_no_run_and_no_row(
    db: Session,
    tmp_path: Path,
    config: Any,
    kwargs: dict[str, Any],
    setup_kwargs: dict[str, Any],
    refusal: str,
) -> None:
    setup = _Setup(db, tmp_path, config, **setup_kwargs)

    with pytest.raises(UnprocessableError, match=refusal):
        await setup.start(**kwargs)

    assert setup.rows() == ([], [])


@pytest.mark.parametrize(
    "text",
    [
        nested_aliases(60),
        "a: &a {b: *a}\n",
        f"s: &s {'x' * 2000}\nl: [{', '.join(['*s'] * 1500)}]\n",
        f"l: [&m {{{'k' * 1000}: 1}}{', *m' * 1500}]\n",
    ],
    ids=["nested-aliases", "self-reference", "long-string", "long-key"],
)
async def test_a_config_that_aliases_blow_up_is_refused(
    db: Session, tmp_path: Path, text: str
) -> None:
    setup = _Setup(db, tmp_path, STUDY_CONFIG)
    put_file(setup.project, STUDY_CONFIG_FILE, text.encode())

    with pytest.raises(UnprocessableError, match="too large"):
        await setup.start()

    assert setup.rows() == ([], [])


@pytest.mark.parametrize("bomb", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
@pytest.mark.parametrize(
    "name",
    [STUDY_CONFIG_FILE, "config/config.default.yaml", "config/config.yaml"],
    ids=["study", "default", "installed"],
)
async def test_a_bomb_refuses_the_change_run(
    db: Session, tmp_path: Path, name: str, bomb: str
) -> None:
    setup = _Setup(db, tmp_path, STUDY_CONFIG)
    put_file(setup.project, name, bomb.encode())

    with pytest.raises(UnprocessableError, match="too large"):
        await setup.start()

    assert setup.rows() == ([], [])


async def test_an_unparseable_study_config_is_refused_without_its_text(
    db: Session, tmp_path: Path
) -> None:
    setup = _Setup(db, tmp_path, STUDY_CONFIG)
    put_file(setup.project, STUDY_CONFIG_FILE, b"secret: hunter2: x\n")

    with pytest.raises(UnprocessableError, match="ScannerError") as refusal:
        await setup.start()

    assert "hunter2" not in str(refusal.value)
    assert setup.rows() == ([], [])


async def test_a_change_run_counts_targets_and_verify_paths_together(
    db: Session, tmp_path: Path
) -> None:
    # 3000 years render 6002 targets and 6000 verify paths, each under the cap.
    setup = _Setup(db, tmp_path, STUDY_CONFIG)
    years = {"planning_horizons": list(range(2025, 5025))}
    put_file(setup.project, "config/config.yaml", yaml.safe_dump(years).encode())

    with pytest.raises(UnprocessableError, match="10,000"):
        await setup.start()

    assert setup.rows() == ([], [])


async def test_an_unprofiled_change_run_verifies_its_network_targets(
    db: Session, tmp_path: Path
) -> None:
    setup = _Setup(db, tmp_path, STUDY_CONFIG, profiled=False)

    await setup.start(targets=["results/x.nc", "solve_networks"])

    (run,), (row,) = setup.rows()
    assert row.verify == [{"stage": "solved", "path": "results/x.nc"}]
    assert run.snakemake_args == ["--", "results/x.nc", "solve_networks"]


async def test_a_run_from_another_stage_stays_unlinked(
    db: Session, tmp_path: Path
) -> None:
    setup = _Setup(db, tmp_path, STUDY_CONFIG, node="study_scope")

    with pytest.raises(UnprocessableError, match="change stage"):
        await setup.start(reference="alpha-base")
    await setup.start()

    (run,), rows = setup.rows()
    assert (run.study_id, rows) == (None, [])
