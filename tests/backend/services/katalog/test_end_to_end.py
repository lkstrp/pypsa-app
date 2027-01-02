"""A run's life in a project: published, listed, attached, superseded, withdrawn."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pypsa
import pytest

from pypsa_app.backend.agent import katalog_tools
from pypsa_app.backend.database import new_session
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.services.katalog import publish
from pypsa_app.backend.services.networks import reconcile
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import local_store, project_dir
from pypsa_app.backend.workdir.tree import resolve_visible
from tests.support.agent import deps_for, run_context
from tests.support.katalog import FakeKatalog, age_copy, write_run
from tests.support.networks import check_by_study, listed_states
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

MODEL = "pypsa-eur"
NETWORK = "katalog/alpha/networks/solved_2030.nc"
RECORD = "katalog/alpha/networks/solved_2030.record"


def _files(root: Path) -> dict[str, tuple[str | None, bytes]]:
    """Every file under `root` with its link target and bytes."""
    return {
        str(path.relative_to(root)): (
            str(path.readlink()) if path.is_symlink() else None,
            path.read_bytes(),
        )
        for path in root.rglob("*")
        if path.is_file()
    }


def _opens(project: Project) -> str:
    """Open the attached network as the app does, fetching it first, and name it."""
    resolve_visible(project, NETWORK, must_exist=True)
    return pypsa.Network(project_dir(project) / NETWORK).name


@pytest.mark.parametrize("mode", ["local", "server"])
async def test_an_attached_run_outlives_the_katalog(
    db: Session,
    katalog: FakeKatalog,
    tmp_path: Path,
    mode: str,
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    project.model_id = MODEL
    db.commit()
    root = project_dir(project)
    # A record lost with the workdir is converted again only for a checked path.
    check_by_study(db, project, NETWORK)
    ctx = run_context(
        deps_for(
            db,
            user=owner,
            project_row=project,
            project=ProjectDirInfo(
                project_id=str(project.id), workdir=str(root), model_id=MODEL
            ),
        )
    )

    katalog.publish(write_run(tmp_path / "v1", "alpha", horizons=(2030, 2040)))
    settings_override(katalog={"url": katalog.url})

    [row] = (await katalog_tools.find_runs(ctx))["runs"]
    assert (row["id"], row["horizons"], row["attached"]) == (
        "alpha",
        [2030, 2040],
        None,
    )
    assert all(f["size_with_record"] > f["size"] > 0 for f in row["files"])
    assert row["total_size"] == sum(f["size_with_record"] for f in row["files"])

    attached = await katalog_tools.attach_run(ctx, "alpha", [row["files"][0]["path"]])

    assert sorted(attached["placed"]) == [NETWORK, RECORD]
    assert not (root / "katalog/alpha/networks/solved_2040.nc").exists()
    assert listed_states(db, project) == {RECORD: "ready"}

    newer = write_run(tmp_path / "v2", "alpha", horizons=(2030, 2040), version=2)
    katalog.publish(newer, reason="solved again")
    age_copy(settings.data_dir_path)
    before = _files(root / "katalog")

    [row] = (await katalog_tools.find_runs(ctx))["runs"]

    assert row["version"] == 2
    assert row["attached"] == {
        "version": 1,
        "files": ["networks/solved_2030.nc"],
        "standing": "outdated",
        "reason": "solved again",
    }
    assert _files(root / "katalog") == before

    if mode == "server":
        assert hub.publish_project(project.id).version is not None
    katalog.withdraw("alpha", "wrong costs")
    publish.clean(katalog.bucket, now=datetime.now(UTC) + timedelta(31), dry_run=False)
    assert list(katalog.bucket.list_objects(publish.OBJECTS)) == []
    katalog.stop()
    age_copy(settings.data_dir_path)

    assert _opens(project) == "alpha-v1-2030"
    if mode == "server":
        shutil.rmtree(local_store().root / "objects")
        assert not (root / NETWORK).exists()  # a dangling link
        store = hub.HubStore(new_session, durable_tier(), project.id)
        assert NETWORK in {f.path for f in store.snapshot(None).files}
        assert _opens(project) == "alpha-v1-2030"
        reconcile.reconcile(project)
        assert (root / RECORD / "manifest.json").is_file()
