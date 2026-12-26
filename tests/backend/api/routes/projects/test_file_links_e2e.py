"""Minted links followed into the file host, in-process, in both modes."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.api.routes.project_files import router
from pypsa_app.backend.filehost.tokens import BlobSource, WorkdirRef
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.api.routes.projects.helpers import BIG, add_run
from tests.support.file_links import (
    add_snapshot,
    file_host_client,
    follow,
    get_link,
)
from tests.support.workdir import add_live_run, put_file

if TYPE_CHECKING:
    from fastapi import FastAPI

    from pypsa_app.backend.models import Project


@pytest.fixture
def routers():
    return ((router, "/projects"),)


def fetch(app: FastAPI, project: Project, path: str, at: str = "") -> bytes:
    out = get_link(app, project, path, at)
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
    out = get_link(app, project, "x.bin", as_="inline")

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
    out = get_link(app, project, "x.txt")
    path.write_bytes(b"after!!")

    res = follow(file_host_client(app.state.file_host_origin), out["url"])

    assert res.status_code in (404, 410)


def test_server_mode_serves_every_kind_of_source(hubenv) -> None:
    db, project, app = hubenv
    (project_dir(project) / "results/small.csv").unlink()
    put_file(project, "results/small.csv", b"on disk now")
    run = add_live_run(db, project, RunStatus.COMPLETED)
    add_snapshot(db, project, {"results/small.csv": b"from run"}, version=2, run=run)
    live = add_live_run(db, project, RunStatus.RUNNING)

    # Minting leaves a cold blob in the bucket.
    get_link(app, project, "results/big.nc")
    assert not (project_dir(project) / "results/big.nc").exists()
    big, small, now = "results/big.nc", "results/small.csv", b"on disk now"
    # Only a changed workdir file is read from the disk, and it is not hashed.
    for path, at, data, kind in (
        (big, "", BIG, BlobSource),
        (big, "v1", BIG, BlobSource),
        (small, "", now, WorkdirRef),
        (small, "v1", b"abc", BlobSource),
        (small, "v2", b"from run", BlobSource),
        (small, f"run:{run.id}", b"from run", BlobSource),
        (small, f"run:{live.id}", now, WorkdirRef),
    ):
        source = get_link(app, project, path, at)["claims"].source
        digest = hashlib.sha256(data).hexdigest() if kind is BlobSource else None
        assert isinstance(source, kind), (path, at)
        assert (source.size, source.digest) == (len(data), digest), (path, at)
        assert fetch(app, project, path=path, at=at) == data
