"""Every network is listed at once, and all but results are converted when opened."""

from __future__ import annotations

import shlex
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.api.routes.project_networks import (
    router as project_networks_router,
)
from pypsa_app.backend.api.routes.projects import local_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.models import ComputeBackendRow, RunStatus
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.events import TS, job_finished, job_info, job_started
from tests.support.fakes.compute import install_in_process_backend
from tests.support.flows import local_git_origin
from tests.support.git import seed_workflow
from tests.support.jobs import drain_jobs, terminal_run
from tests.support.networks import listing, write_nc
from tests.support.pixi import write_fake_pixi
from tests.support.record_copies import solved_dispatch_network
from tests.support.settings import data_dir_apart
from tests.support.users import add_project, admin_user

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

RESULTS = [f"results/r/networks/solved_{year}" for year in (2030, 2040)]
STEPS = [f"resources/r/networks/step_{i}" for i in range(3)]


@pytest.fixture
def settings_overrides(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    # Apart from `tmp_path`, as nothing around the data folder registers.
    return {"app": data_dir_apart(tmp_path_factory)}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (local_router, "/projects"),
        (project_networks_router, "/projects"),
        (charts_router, ""),
        (runs_router, "/runs"),
    )


def records(root: Path) -> list[Path]:
    return sorted(root.rglob("*.record"))


def run_a_study(
    client: TestClient,
    db: Session,
    project_id: uuid.UUID,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """A run over HTTP whose one job writes two results and three steps."""
    install_in_process_backend()
    db.add(ComputeBackendRow(name="local", type="local", is_active=True))
    db.commit()
    network = tmp_path / "solved.nc"
    solved_dispatch_network().export_to_netcdf(network)
    outputs = [f"{stem}.nc" for stem in RESULTS + STEPS]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", str(bindir), prepend=":")
    write_fake_pixi(
        bindir,
        script="\n".join(
            f"mkdir -p {shlex.quote(rel.rsplit('/', 1)[0])} && "
            f"cp {shlex.quote(str(network))} {shlex.quote(rel)}"
            for rel in outputs
        ),
        events=[
            job_info(1, "all", output=outputs),
            job_started(1),
            job_finished(1, ts=TS),
        ],
    )
    res = client.post("/runs/", json={"project_id": str(project_id)})
    assert res.status_code == 201, res.text
    run_id = res.json()["id"]
    assert terminal_run(uuid.UUID(run_id)).status is RunStatus.COMPLETED
    return run_id


def test_a_step_is_converted_when_opened_and_dropped_when_rewritten(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    seed_workflow(project.id, local_git_origin())
    db.refresh(project)
    project.model_id = "pypsa-eur"
    db.commit()
    root = project_dir(project)
    client = TestClient(app)
    project_id = str(project.id)

    run_id = run_a_study(client, db, project.id, tmp_path, monkeypatch)

    entries = listing(client, project_id)
    assert {path: (e["state"], e["run_id"]) for path, e in entries.items()} == {
        **{f"{stem}.record": ("ready", run_id) for stem in RESULTS},
        **{f"{stem}.record": ("available", run_id) for stem in STEPS},
    }

    step = f"{STEPS[0]}.record"

    def detail() -> dict:
        res = client.get(
            f"/projects/{project_id}/networks/detail", params={"path": step}
        )
        assert res.status_code == 200, res.text
        return res.json()

    def render() -> tuple[int, dict]:
        definition = {
            "source": "statistics",
            "form": "stacked_bar",
            "query": {"metric": "supply"},
            "networks": [step],
        }
        res = client.post(
            "/charts/render",
            json={"project_id": project_id, "definition": definition},
        )
        return res.status_code, res.json()

    opened = detail()
    assert (opened["state"], opened["run_id"]) == ("converting", run_id)
    drain_jobs(kinds=("reconcile",))
    ready = detail()
    assert (ready["state"], ready["run_id"]) == ("ready", run_id)
    assert ready["components_count"]
    assert listing(client, project_id)[step]["run_id"] == run_id
    status, drawn = render()
    assert status == 200, drawn

    write_nc(root / f"{STEPS[0]}.nc", name="rewritten")

    # The new file is unchecked until the reconcile this listing queues has run.
    assert listing(client, project_id)[step]["version"] is None
    drain_jobs(kinds=("reconcile",))
    assert listing(client, project_id)[step]["state"] == "available"
    assert not (root / step).exists()
    status, refused = render()
    assert (status, refused["code"]) == (409, "network_converting")
    asked = detail()
    assert (asked["state"], asked["version"], asked["components_count"]) == (
        "converting",
        None,
        None,
    )


def test_a_folder_without_a_model_is_listed_and_not_converted(
    app: FastAPI, tmp_path: Path
) -> None:
    folder = tmp_path / "networks-only"
    for i in range(20):
        write_nc(folder / f"network_{i}.nc")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(folder)})
    assert res.status_code == 201, res.text
    project_id = res.json()["id"]
    listing(client, project_id)
    drain_jobs(kinds=("reconcile",))

    assert records(folder) == []
    assert {e["state"] for e in listing(client, project_id).values()} == {"available"}
    assert len(listing(client, project_id)) == 20
