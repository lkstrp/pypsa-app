"""Listing a project's files at a point in time, and the routes it replaces."""

from __future__ import annotations

import hashlib
import sys
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_files import router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.workdir.paths import project_dir
from runner.plugin.pypsa_app_snapshot._walk import save_state
from tests.support.file_links import add_snapshot, file_host_client, follow, get_link
from tests.support.settings import settings_override
from tests.support.users import (
    add_project,
    add_user,
    anonymous,
    authenticate_as,
)
from tests.support.workdir import add_live_run, put_file

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def routers():
    return (
        (router, "/projects"),
        (projects_router, "/projects"),
        (runs_router, "/runs"),
    )


def listing(app: FastAPI, project: Project, **params: str) -> dict[str, Any]:
    res = TestClient(app).get(f"/projects/{project.id}/files", params=params)
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def test_a_listing_carries_size_type_and_digests_without_hashing(
    local, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project, app = local
    known = put_file(project, "out/known.csv", b"abc")
    put_file(project, "out/new.json", b"{}")
    put_file(project, "out/sub/inner.txt", b"x")
    st = known.stat()
    save_state(
        project_dir(project),
        st.st_mtime_ns + 10,
        {"out/known.csv": [st.st_ino, st.st_size, st.st_mtime_ns, "d" * 64]},
    )

    def boom(*_a: object, **_k: object) -> str:
        raise AssertionError("a listing must not hash")

    monkeypatch.setattr(
        sys.modules["runner.plugin.pypsa_app_snapshot._walk"], "hash_file", boom
    )
    monkeypatch.setattr("runner.contentstore.stream_digest", boom)

    body = listing(app, project, path="out")

    assert body["path"] == "out"
    assert body["at"] == ""
    assert body["stale"] is False
    assert body["run_id"] is None
    assert body["entries"] == [
        {
            "name": "sub",
            "path": "out/sub",
            "kind": "dir",
            "size": None,
            "media_type": None,
            "digest": None,
        },
        {
            "name": "known.csv",
            "path": "out/known.csv",
            "kind": "file",
            "size": 3,
            "media_type": "text/csv",
            "digest": "d" * 64,
        },
        {
            "name": "new.json",
            "path": "out/new.json",
            "kind": "file",
            "size": 2,
            "media_type": "application/json",
            "digest": None,
        },
    ]


def test_the_root_listing_hides_dot_names(local) -> None:
    _db, project, app = local
    put_file(project, "results/a.csv", b"a")
    put_file(project, ".pypsa-app/project.json", b"{}")

    body = listing(app, project)

    assert body["path"] == ""
    assert [e["path"] for e in body["entries"]] == ["results"]


def test_a_live_run_marks_the_listing_stale(local) -> None:
    db, project, app = local
    put_file(project, "a.txt", b"a")
    run = add_live_run(db, project, RunStatus.RUNNING)

    body = listing(app, project)

    assert body["stale"] is True
    assert body["run_id"] == str(run.id)


def test_a_listing_at_a_version_comes_from_its_snapshot(local) -> None:
    db, project, app = local
    settings_override(mode="server")
    add_snapshot(
        db,
        project,
        {"results/a.csv": b"aaa", "results/deep/b.nc": b"bb", ".hidden/x": b"x"},
        version=1,
    )
    put_file(project, "results/other.csv", b"now")

    root = listing(app, project, at="v1")
    sub = listing(app, project, at="v1", path="results")

    assert root["at"] == "v1"
    assert root["stale"] is False
    assert [(e["path"], e["kind"]) for e in root["entries"]] == [("results", "dir")]
    assert [(e["path"], e["kind"], e["size"]) for e in sub["entries"]] == [
        ("results/deep", "dir", None),
        ("results/a.csv", "file", 3),
    ]
    assert sub["entries"][1]["digest"] == hashlib.sha256(b"aaa").hexdigest()
    assert sub["entries"][1]["media_type"] == "text/csv"


def test_a_listing_at_a_run_comes_from_the_snapshot_it_produced(local) -> None:
    db, project, app = local
    settings_override(mode="server")
    run = add_live_run(db, project, RunStatus.COMPLETED)
    add_snapshot(db, project, {"out.txt": b"run"}, version=2, run=run)

    body = listing(app, project, at=f"run:{run.id}")

    assert [e["path"] for e in body["entries"]] == ["out.txt"]
    assert body["source"] == "version"


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_run_without_a_snapshot_lists_the_current_files_and_says_so(local) -> None:
    db, project, app = local
    put_file(project, "a.txt", b"a")
    run = add_live_run(db, project, RunStatus.COMPLETED)

    assert listing(app, project)["source"] == "current"
    assert listing(app, project, at=f"run:{run.id}")["source"] == "current"


@pytest.mark.parametrize(
    ("params", "status", "detail"),
    [
        ({"at": "v9"}, 404, "No version 9"),
        ({"at": "v1", "path": "nope"}, 404, "Folder not found in version 1: nope"),
        ({"path": "nope"}, 404, "File not found: nope"),
        ({"at": "head"}, 422, "Invalid at='head'"),
        ({"path": "../.."}, 403, "outside allowed directory"),
        ({"at": "v1", "path": "../.."}, 403, "outside allowed directory"),
    ],
)
def test_a_listing_of_a_bad_version_or_path_is_refused(
    local, params: dict[str, str], status: int, detail: str
) -> None:
    db, project, app = local
    settings_override(mode="server")
    add_snapshot(db, project, {"a.txt": b"a"}, version=1)

    res = TestClient(app).get(f"/projects/{project.id}/files", params=params)

    assert res.status_code == status
    assert detail in res.json()["detail"]


@pytest.mark.parametrize(
    ("role", "instance_visible", "status", "fragment"),
    [
        ("anonymous", False, 401, "Authentication required"),
        ("stranger", False, 404, "Project not found"),
        ("stranger", True, 200, "results/out.csv"),
    ],
)
def test_the_listing_needs_a_session_and_read_access(
    app: FastAPI,
    db: Session,
    role: str,
    *,
    instance_visible: bool,
    status: int,
    fragment: str,
) -> None:
    project = add_project(db, add_user(db), instance_visible=instance_visible)
    put_file(project, "results/out.csv", b"data")
    if role == "anonymous":
        anonymous(app)
    else:
        authenticate_as(app, add_user(db))

    res = TestClient(app).get(
        f"/projects/{project.id}/files", params={"path": "results"}
    )

    assert res.status_code == status
    assert fragment in res.text


def test_the_listing_the_links_and_the_redirect_do_not_shadow_each_other(local) -> None:
    _db, project, app = local
    put_file(project, "files/links", b"x")
    client = TestClient(app)
    base = f"/projects/{project.id}/files"

    assert client.get(base).json()["entries"][0]["path"] == "files"
    assert client.post(f"{base}/links", json={"items": []}).status_code == 405
    redirect = client.get(f"{base}/files/links", follow_redirects=False)
    assert redirect.status_code == 307


@pytest.mark.parametrize(
    "url",
    [
        "/projects/{p}/workdir",
        "/projects/{p}/workdir/a.txt",
        "/runs/{r}/outputs/a.txt",
    ],
)
def test_the_old_file_routes_are_gone(local, url: str) -> None:
    db, project, app = local
    put_file(project, "a.txt", b"a")
    run = add_live_run(db, project, RunStatus.COMPLETED)

    res = TestClient(app).get(url.format(p=project.id, r=run.id))

    assert res.status_code in (404, 405)


def test_the_text_logs_carry_nosniff(local) -> None:
    db, project, app = local
    run = add_live_run(db, project, RunStatus.COMPLETED)
    client = TestClient(app)

    text = client.get(f"/runs/{run.id}/logs", params={"format": "text"})
    snapshot = client.get(f"/runs/{run.id}/logs", params={"format": "json"})

    assert text.headers["x-content-type-options"] == "nosniff"
    assert text.headers["content-type"].startswith("text/plain")
    assert snapshot.headers["x-content-type-options"] == "nosniff"


def test_a_listed_image_opens_inline_and_other_files_download(local) -> None:
    _db, project, app = local
    png = b"\x89PNG\r\n\x1a\nfake"
    put_file(project, "figures/plot.png", png)
    put_file(project, "figures/plot.svg", b"<svg><script>x</script></svg>")
    client = file_host_client()

    inline = get_link(app, project, "figures/plot.png", as_="inline")
    svg = get_link(app, project, "figures/plot.svg", as_="download")
    image = follow(client, inline["url"])
    drawing = follow(client, svg["url"])

    assert image.content == png
    assert image.headers["content-type"] == "image/png"
    assert image.headers["content-disposition"].startswith("inline")
    assert drawing.headers["content-disposition"].startswith("attachment")
    assert drawing.headers["x-content-type-options"] == "nosniff"
