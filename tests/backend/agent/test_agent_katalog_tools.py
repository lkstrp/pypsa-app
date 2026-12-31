"""The Katalog tools, from the fake Katalog."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import katalog_tools
from pypsa_app.backend.models import ProjectRole, User
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent import deps_for, run_context
from tests.support.hubstore import private_bucket  # noqa: F401
from tests.support.katalog import FakeKatalog, age_copy, katalog, write_run  # noqa: F401
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge
from tests.support.settings import settings_override
from tests.support.template import MODEL as TEMPLATE_MODEL
from tests.support.template import source_state
from tests.support.users import add_member, add_project, add_user
from tests.support.workdir import add_live_run
from tests.support.worlds import unfilled_deps, unfilled_env  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.models import Project

MODEL = "alpha"
PIN = "ee7c6d86e475ee17a6af6d49ebf5ba8118b16723"
FIRST = "networks/solved_2030.nc"
SECOND = "networks/solved_2040.nc"


@pytest.fixture(autouse=True)
def _configured(
    engine_db: Session,
    private_bucket: None,  # noqa: F811
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    # Publishing checks a run's model and quantities against the knowledge tree.
    settings_override(
        katalog={"url": katalog.url},
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": MODEL},
    )


@pytest.fixture
def owner(engine_db: Session) -> User:
    return add_user(engine_db)


@pytest.fixture
def project(engine_db: Session, owner: User) -> Project:
    project = add_project(engine_db, owner)
    project.model_id = MODEL
    engine_db.commit()
    return project


@pytest.fixture
def deps(engine_db: Session, owner: User, project: Project) -> TurnDeps:
    info = ProjectDirInfo(
        project_id=str(project.id),
        workdir=str(project_dir(project)),
        model_id=MODEL,
    )
    return deps_for(
        engine_db,
        user=owner,
        project_row=project,
        project=info,
        knowledge=fixture_knowledge(),
    )


def publish(
    katalog: FakeKatalog,  # noqa: F811
    root: Path,
    run_id: str,
    reason: str | None = None,
    **fields,
) -> Path:
    entry = write_run(root, run_id, **{"model": MODEL} | fields)
    katalog.publish(entry, reason=reason)
    return entry


async def find(deps: TurnDeps, topic_id: str | None = None) -> dict:
    return await katalog_tools.find_runs(run_context(deps), topic_id)


async def attach(deps: TurnDeps, run: str, *args, **kwargs) -> dict:
    return await katalog_tools.attach_run(run_context(deps), run, *args, **kwargs)


async def test_a_row_carries_sizes_versions_and_what_the_project_holds(
    deps: TurnDeps,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish(katalog, tmp_path / "a", "alpha-run", horizons=(2030, 2040))
    await attach(deps, "alpha-run", [FIRST])

    found = await find(deps)

    assert (found["katalog"], found["note"]) == ("fresh", None)
    [row] = found["runs"]
    assert (row["id"], row["version"], row["weather_year"]) == ("alpha-run", 1, 2013)
    assert (row["countries"], row["horizons"]) == (1, [2030, 2040])
    assert row["contributor"]
    assert row["source_commit"] == "a" * 8
    assert row["stale_ref"] is True
    assert row["missing"] == []
    first, second = row["files"]
    assert (first["path"], first["horizon"]) == (FIRST, 2030)
    assert first["size"] == (tmp_path / "a" / "alpha-run" / FIRST).stat().st_size
    assert first["size_with_record"] > first["size"]
    assert row["total_size"] == first["size_with_record"] + second["size_with_record"]
    assert row["attached"] == {
        "version": 1,
        "files": [FIRST],
        "standing": "current",
        "reason": None,
    }
    deps.project = replace(deps.project, model_id="another-model")
    assert (await find(deps))["runs"] == []


async def test_a_topic_ranks_the_runs_by_what_they_miss(
    deps: TurnDeps,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish(katalog, tmp_path / "a", "aaa", provides=[])
    publish(
        katalog,
        tmp_path / "b",
        "zzz",
        source={"repository": "https://example.org/model", "commit": PIN},
    )

    found = await find(deps, "alpha")

    assert [(r["id"], r["missing"], r["stale_ref"]) for r in found["runs"]] == [
        ("zzz", [], False),
        ("aaa", ["system-cost"], True),
    ]
    assert found["runs"][0]["attached"] is None


async def test_a_topic_needs_a_knowledge_base_and_the_listing_does_not(
    deps: TurnDeps,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish(katalog, tmp_path, "alpha-run")
    deps.knowledge = None

    with pytest.raises(ModelRetry, match="knowledge base"):
        await find(deps, "alpha")
    assert [r["id"] for r in (await find(deps))["runs"]] == ["alpha-run"]


async def test_a_user_without_a_role_gets_no_listing(
    deps: TurnDeps,
    engine_db: Session,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish(katalog, tmp_path, "alpha-run")
    deps.user_id = add_user(engine_db).id

    assert await find(deps) == {"error": "Project not found"}


@pytest.mark.parametrize(
    ("state", "note"),
    [
        ("off", "turned off"),
        ("missing", "could not be read"),
        ("stale", "could not be updated"),
    ],
)
async def test_an_unavailable_katalog_says_so(
    deps: TurnDeps,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
    state: str,
    note: str,
) -> None:
    publish(katalog, tmp_path, "alpha-run")
    if state == "off":
        settings_override(katalog={"url": ""})
    else:
        if state == "stale":
            await find(deps)
            age_copy(settings.data_dir_path)
        katalog.stop()

    found = await find(deps)

    assert found["katalog"] == state
    assert note in found["note"]
    assert [r["id"] for r in found["runs"]] == (
        ["alpha-run"] if state == "stale" else []
    )


async def test_attaching_with_the_katalog_off_is_an_error(deps: TurnDeps) -> None:
    settings_override(katalog={"url": ""})

    refused = await attach(deps, "alpha-run")

    assert "turned off" in refused["error"]


@pytest.mark.parametrize("retired", ["outdated", "withdrawn"])
async def test_both_tools_say_why_an_attached_version_is_retired_and_keep_it(
    deps: TurnDeps,
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
    retired: str,
) -> None:
    publish(katalog, tmp_path / "v1", "alpha-run")
    placed = await attach(deps, "alpha-run")
    assert f"katalog/alpha-run/{FIRST}" in placed["placed"]
    assert placed["standing"] == "current"
    network = project_dir(project) / "katalog" / "alpha-run" / FIRST
    held = network.read_bytes()
    if retired == "outdated":
        publish(katalog, tmp_path / "v2", "alpha-run", version=2, reason="solved again")
    else:
        katalog.withdraw("alpha-run", "solved again")
    age_copy(settings.data_dir_path)

    [row] = (await find(deps))["runs"]
    again = await attach(deps, "alpha-run")

    assert row["attached"]["version"] == 1
    assert (row["attached"]["standing"], row["attached"]["reason"]) == (
        retired,
        "solved again",
    )
    assert (again["version"], again["standing"]) == (1, retired)
    assert again["note"] == "solved again"
    assert again["placed"] == []
    assert network.read_bytes() == held


async def test_attach_leaves_an_unfilled_project_unfilled(
    unfilled_deps: TurnDeps,  # noqa: F811
    unfilled_env,  # noqa: F811
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    db, _user, project = unfilled_env
    settings_override(katalog={"url": katalog.url})
    publish(katalog, tmp_path / "k", "alpha-run", model=TEMPLATE_MODEL, provides=[])

    result = await attach(unfilled_deps, "alpha-run")

    assert f"katalog/alpha-run/{FIRST}" in result["placed"]
    assert source_state(db, project) == "unfilled"
    assert not (project_dir(project) / "Snakefile").exists()


@pytest.mark.parametrize("blocked", ["viewer", "live run"])
async def test_a_refused_attach_is_an_error_result(
    deps: TurnDeps,
    engine_db: Session,
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
    blocked: str,
) -> None:
    publish(katalog, tmp_path, "alpha-run")
    if blocked == "viewer":
        viewer = add_user(engine_db)
        add_member(engine_db, project, viewer, ProjectRole.VIEWER)
        deps.user_id = viewer.id
    else:
        live = add_live_run(engine_db, project)

    refused = await attach(deps, "alpha-run")

    assert set(refused) == {"error"}
    if blocked == "live run":
        assert f"cancel_run({live.id})" in refused["error"]
    assert not (project_dir(project) / "katalog").exists()
