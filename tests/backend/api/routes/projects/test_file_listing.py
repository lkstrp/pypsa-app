"""Listing a project's files at a point in time, and the routes it replaces."""

from __future__ import annotations

import hashlib
import sys
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend import bucket as bucket_pkg
from pypsa_app.backend.api.routes.project_files import router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.workdir.paths import local_store, project_dir
from runner.plugin.pypsa_app_snapshot._walk import save_state
from tests.support.bucket import evict_local
from tests.support.file_links import add_snapshot, file_host_client, follow, get_link
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.users import (
    add_project,
    add_user,
    anonymous,
    authenticate_as,
)
from tests.support.workdir import add_live_run, link_cached_output, put_file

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


def compare(app: FastAPI, project: Project, run: object, path: str) -> Any:
    return TestClient(app).get(
        f"/projects/{project.id}/run-file", params={"path": path, "run_id": str(run)}
    )


def kept_run(db: Session, project: Project) -> str:
    """A settled run of a server-mode project that keeps `out.csv`."""
    settings_override(mode="server")
    run = add_live_run(db, project, RunStatus.COMPLETED)
    add_snapshot(db, project, {"out.csv": b"kept"}, version=1, run=run)
    return str(run.id)


@pytest.mark.parametrize(
    ("current", "differs"),
    [(b"kept", False), (b"else", True), (b"longer", True), (None, True)],
    ids=["same", "same-size", "other-size", "deleted"],
)
def test_a_kept_version_is_compared_with_the_current_file(
    local, current: bytes | None, *, differs: bool
) -> None:
    db, project, app = local
    run = kept_run(db, project)
    if current is not None:
        put_file(project, "out.csv", current)

    res = compare(app, project, run, "./out.csv")

    assert res.status_code == 200, res.text
    assert res.json() == {"kept": True, "differs": differs}


def test_a_comparison_takes_the_walk_state_digest_without_reading(local) -> None:
    db, project, app = local
    run = kept_run(db, project)
    st = put_file(project, "out.csv", b"else").stat()
    # The row claims the kept digest, which only a read of the file would refute.
    save_state(
        project_dir(project),
        st.st_mtime_ns + 10,
        {
            "out.csv": [
                st.st_ino,
                st.st_size,
                st.st_mtime_ns,
                hashlib.sha256(b"kept").hexdigest(),
            ]
        },
    )

    assert compare(app, project, run, "out.csv").json() == {
        "kept": True,
        "differs": False,
    }


@pytest.fixture
def bucketed(local, monkeypatch: pytest.MonkeyPatch):
    """`local` with a bucket, so a kept blob can live there alone."""
    for _ in hub_bucket(monkeypatch):
        yield local


def test_a_link_to_the_kept_blob_does_not_differ(bucketed) -> None:
    db, project, app = bucketed
    run = kept_run(db, project)
    digest = hashlib.sha256(b"kept").hexdigest()
    bucket_pkg.bucket().put_bytes(f"objects/{digest}", b"kept")
    evict_local([digest])
    link_cached_output(project, "out.csv", local_store().local_path(digest))

    assert compare(app, project, run, "out.csv").json() == {
        "kept": True,
        "differs": False,
    }


def test_a_file_another_live_run_holds_back_does_not_differ(local) -> None:
    db, project, app = local
    run = kept_run(db, project)
    add_live_run(db, project)

    assert compare(app, project, run, "out.csv").json() == {
        "kept": True,
        "differs": False,
    }


def test_a_comparison_with_the_bucket_down_is_retryable(
    bucketed, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, app = bucketed
    run = kept_run(db, project)
    evict_local([hashlib.sha256(b"kept").hexdigest()])

    def down(_digest: str) -> None:
        raise BucketUnavailableError("bucket down")

    monkeypatch.setattr(bucket_pkg.bucket(), "head_blob", down)

    res = compare(app, project, run, "out.csv")

    assert res.status_code == 503, res.text


@pytest.mark.parametrize(
    "case",
    ["live", "unpublished", "dropped", "other-path", "blob-gone", "local"],
)
def test_a_run_without_a_kept_version_does_not_differ(local, case: str) -> None:
    db, project, app = local
    settings_override(mode="local" if case == "local" else "server")
    put_file(project, "out.csv", b"now")
    status = RunStatus.RUNNING if case == "live" else RunStatus.COMPLETED
    published = False if case == "unpublished" else None
    run = add_live_run(db, project, status, published=published)
    if case != "dropped":
        path = "else.csv" if case == "other-path" else "out.csv"
        add_snapshot(db, project, {path: b"kept"}, version=1, run=run)
    if case == "blob-gone":
        bucket_pkg.client.install(None)  # the hub tier is then the only copy
        digest = hashlib.sha256(b"kept").hexdigest()
        local_store().root.joinpath("objects", digest[:2], digest).unlink()

    res = compare(app, project, run.id, "out.csv")

    assert res.status_code == 200, res.text
    assert res.json() == {"kept": False, "differs": False}


def test_a_comparison_refuses_a_foreign_run_and_path_escapes(local) -> None:
    db, project, app = local
    run = kept_run(db, project)
    other = add_project(db, add_user(db))
    foreign = add_live_run(db, other, RunStatus.COMPLETED)

    res = compare(app, project, foreign.id, "out.csv")
    assert (res.status_code, res.json()["detail"]) == (404, "Run not found")
    assert compare(app, project, run, "../out.csv").status_code == 403
    assert compare(app, project, run, "/etc/passwd").status_code == 403
