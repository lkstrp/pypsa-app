"""Minted links followed into the file host, in-process, in both modes."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.api.routes.project_files import router
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.settings import current
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.api.routes.projects.helpers import add_run
from tests.support.file_links import (
    add_snapshot,
    file_host_client,
    follow,
    post_links,
)
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.workdir import add_live_run, put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

BIG = bytes(range(256)) * 4


@pytest.fixture
def routers():
    return ((router, "/projects"),)


def fetch(app: FastAPI, project: Project, **item: Any) -> bytes:
    (out,) = post_links(app, project, item)
    assert "url" in out, out
    res = follow(file_host_client(app.state.file_host_origin), out["url"])
    assert res.status_code == 200, res.text
    return res.content


def test_local_mode_serves_current_and_a_run_at_the_current_disk(
    store_env, app: FastAPI
) -> None:
    db, _user, project = store_env
    put_file(project, "out/data.csv", b"a,b\n1,2\n")
    run = add_run(db, project)

    assert fetch(app, project, path="out/data.csv") == b"a,b\n1,2\n"
    assert fetch(app, project, path="out/data.csv", at=f"run:{run.id}") == b"a,b\n1,2\n"


def test_local_mode_ranges_and_inline_work_through_the_link(
    store_env, app: FastAPI
) -> None:
    _db, _user, project = store_env
    put_file(project, "x.bin", BIG)
    (out,) = post_links(app, project, {"path": "x.bin", "as": "inline"})

    res = follow(
        file_host_client(app.state.file_host_origin), out["url"], range="bytes=2-9"
    )

    assert res.status_code == 206
    assert res.content == BIG[2:10]


def test_a_workdir_file_changed_after_mint_is_cut_not_served(
    store_env, app: FastAPI
) -> None:
    _db, _user, project = store_env
    path = put_file(project, "x.txt", b"before")
    (out,) = post_links(app, project, {"path": "x.txt"})
    path.write_bytes(b"after!!")

    res = follow(file_host_client(app.state.file_host_origin), out["url"])

    assert res.status_code in (404, 410)


@pytest.fixture
def hubenv(
    store_env, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, FastAPI]]:
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store={"lazy_min_bytes": 100})
        app.state.file_host_origin = current().store.file_host_url
        put_file(project, "results/big.nc", BIG)
        put_file(project, "results/small.csv", b"abc")
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version == 1
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        yield db, project, app


def test_server_mode_serves_every_kind_of_source(hubenv) -> None:
    db, project, app = hubenv
    (project_dir(project) / "results/small.csv").unlink()
    put_file(project, "results/small.csv", b"on disk now")
    run = add_live_run(db, project, RunStatus.COMPLETED)
    add_snapshot(db, project, {"results/small.csv": b"from run"}, version=2, run=run)
    live = add_live_run(db, project, RunStatus.RUNNING)

    # A cold blob streams from the bucket without landing in the workdir.
    assert fetch(app, project, path="results/big.nc") == BIG
    assert fetch(app, project, path="results/big.nc", at="v1") == BIG
    # Workdir ref, snapshot versions and a settled run's version.
    assert fetch(app, project, path="results/small.csv") == b"on disk now"
    assert fetch(app, project, path="results/small.csv", at="v1") == b"abc"
    assert fetch(app, project, path="results/small.csv", at="v2") == b"from run"
    assert (
        fetch(app, project, path="results/small.csv", at=f"run:{run.id}") == b"from run"
    )
    # A live run resolves to the current hub state.
    assert (
        fetch(app, project, path="results/small.csv", at=f"run:{live.id}")
        == b"on disk now"
    )
