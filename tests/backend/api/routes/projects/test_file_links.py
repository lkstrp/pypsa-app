"""Minting file links: resolution, errors and the 307 of the file route."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from pypsa_app.backend.api.deps import Authorized
from pypsa_app.backend.api.no_store import NO_STORE, NoStoreMiddleware
from pypsa_app.backend.api.routes.project_files import router
from pypsa_app.backend.errors import ErrorCode, UnprocessableError
from pypsa_app.backend.filehost import manifests
from pypsa_app.backend.filehost.tokens import (
    BlobSource,
    WorkdirRef,
    verify,
    window_end,
    window_exp,
)
from pypsa_app.backend.models import (
    RunDelivery,
    RunStatus,
    StorePointer,
)
from pypsa_app.backend.services.katalog import index
from pypsa_app.backend.services.projects import file_links
from pypsa_app.backend.services.projects.file_links import mint_url
from pypsa_app.backend.settings import FileHostKey, current
from pypsa_app.backend.workdir.paths import (
    content_store,
    local_store,
    project_dir,
    store_dir,
)
from pypsa_app.backend.workdir.tree import list_workdir
from runner.plugin.pypsa_app_snapshot._walk import save_state
from runner.sitetier import tier_root
from tests.backend.api.routes.projects.helpers import BIG, add_run
from tests.support.door import add_pypsa_eur_run
from tests.support.file_links import (
    add_dirs,
    add_snapshot,
    file_host_client,
    follow,
    get_link,
)
from tests.support.katalog import FakeKatalog, write_run
from tests.support.ratelimit import limit_expensive_to_one
from tests.support.settings import settings_override
from tests.support.statements import captured_statements
from tests.support.users import add_member, add_project, add_user, authenticate_as
from tests.support.workdir import add_live_run, put_file

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

ORIGIN = "http://localhost:8001"
NOW = 1_000_000.0


@pytest.fixture
def routers():
    return ((router, "/projects"),)


def rewrite(project: Project, path: str, data: bytes) -> None:
    """Replace a restored file, which is a read-only copy of a tier object."""
    (project_dir(project) / path).unlink()
    put_file(project, path, data)


def one(
    app: FastAPI, project: Project, path: str, at: str = "", **extra: str
) -> dict[str, Any]:
    """The link of `path`, with the `digest` and `size` its claims carry."""
    out = get_link(app, project, path, at, extra.get("as", "download"))
    if "claims" in out:
        source = out["claims"].source
        digest = source.digest if isinstance(source, (BlobSource, WorkdirRef)) else None
        out |= {"digest": digest, "size": source.size}
    return out


def test_a_file_written_after_the_last_publish_is_a_workdir_ref_without_hashing(
    local, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project, app = local
    put_file(project, "out/new.csv", b"fresh")

    def boom(*_a: object, **_k: object) -> str:
        raise AssertionError("mint must not hash")

    monkeypatch.setattr(
        sys.modules["runner.plugin.pypsa_app_snapshot._walk"], "hash_open", boom
    )
    monkeypatch.setattr("runner.contentstore.stream_digest", boom)
    real = file_links.load_state
    calls: list[bool] = []

    def spy(root: Path) -> Any:
        try:
            asyncio.get_running_loop()
            calls.append(True)
        except RuntimeError:
            calls.append(False)
        return real(root)

    monkeypatch.setattr(file_links, "load_state", spy)

    out = one(app, project, path="out/new.csv")

    assert out["digest"] is None
    assert out["size"] == 5
    assert out["url"].endswith("/new.csv")
    assert not (Path(tier_root(str(store_dir()))) / "objects").exists()
    # The walk state is read once, off the event loop.
    assert calls == [False]


@pytest.mark.parametrize(
    ("state_age_ns", "digest"),
    [(10, "d" * 64), (0, None)],
    ids=["fresh", "not-older-than-the-write"],
)
def test_a_walk_state_entry_supplies_the_digest_only_when_fresh(
    local, state_age_ns: int, digest: str | None
) -> None:
    _db, project, app = local
    path = put_file(project, "out/known.csv", b"abc")
    st = path.stat()
    save_state(
        project_dir(project),
        st.st_mtime_ns + state_age_ns,
        {"out/known.csv": [st.st_ino, st.st_size, st.st_mtime_ns, "d" * 64]},
    )

    assert one(app, project, path="out/known.csv")["digest"] == digest


def test_local_mode_has_no_versions(local) -> None:
    _db, project, app = local
    put_file(project, "a.txt")

    assert one(app, project, path="a.txt", at="v1")["status"] == 404


@pytest.mark.parametrize("at", ["v", "vx", "v-1", "run:", "run:nope", "head", "V1"])
def test_a_malformed_at_is_refused(at: str) -> None:
    with pytest.raises(UnprocessableError, match=re.escape(f"Invalid at='{at}'")):
        file_links.parse_at(at)


def test_a_link_out_of_the_project_or_to_what_cannot_be_served_is_refused(
    local,
) -> None:
    db, project, app = local
    put_file(project, "d/a.txt")
    put_file(project, ".git/config")
    outside = "outside allowed directory"
    folder = "can only be linked as a zip"
    current = [
        ("../outside", "download", 403, outside),
        ("/etc/passwd", "download", 403, outside),
        ("../../secret.png", "download", 403, outside),
        ("d", "download", 422, folder),
        ("", "inline", 422, folder),
        ("d/a.txt", "zip", 422, "Only a folder can be zipped"),
        ("nope", "zip", 404, "File not found: nope"),
        (".git/config", "download", 404, "File not found"),
        ("nope.txt", "download", 404, "File not found: nope.txt"),
    ]
    # A version is read from its rows, which must not open what the disk refuses.
    settings_override(mode="server")
    rows = {"d/a.txt": b"old", ".h/a.txt": b"h", "d/.h/a.txt": b"h"}
    add_snapshot(db, project, rows, version=1)
    version = [
        ("../d/a.txt", "download", 403, outside),
        ("d/../d/a.txt", "download", 403, outside),
        ("/d/a.txt", "download", 403, outside),
        (".h/a.txt", "download", 404, "File not found"),
        ("d/.h/a.txt", "download", 404, "File not found"),
    ]

    for at, refused in (("", current), ("v1", version)):
        for path, as_, status, detail in refused:
            out = one(app, project, path=path, at=at, **{"as": as_})

            assert out["status"] == status, (at, path)
            assert detail in out["detail"]
            assert "url" not in out


def zip_of(app: FastAPI, project: Project, **item: Any) -> tuple[dict[str, Any], Any]:
    out = one(app, project, **{"as": "zip"}, **item)
    assert "url" in out, out
    res = follow(file_host_client(app.state.file_host_origin), out["url"])
    assert res.status_code == 200
    return out, zipfile.ZipFile(io.BytesIO(res.content))


def test_a_folder_zip_holds_the_visible_files_and_skips_the_rest(
    local, tmp_path
) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt", b"aaa")
    put_file(project, "d/sub/b.txt", b"bb")
    put_file(project, "d/.hidden", b"x")
    put_file(project, "d/.git/config", b"x")
    put_file(project, "d/a\\..\\x", b"x")
    put_file(project, "d/run.sh")
    (project_dir(project) / "d/run.sh").chmod(0o755)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    (project_dir(project) / "d/link.txt").symlink_to(outside)

    out, z = zip_of(app, project, path="d")

    assert sorted(z.namelist()) == ["d/a.txt", "d/run.sh", "d/sub/b.txt"]
    assert z.read("d/sub/b.txt") == b"bb"
    assert z.getinfo("d/run.sh").external_attr >> 16 & 0o777 == 0o755
    assert out["size"] == len(z.fp.getvalue())
    assert out["url"].endswith("/d.zip")
    assert urlsplit(out["url"]).hostname.startswith("z")


@pytest.mark.parametrize(
    "target",
    ["aa/evil.example#", "aa/" + "a" * 63, "bb/" + "a" * 64],
    ids=["host", "short", "wrong-shard"],
)
def test_a_link_to_a_tier_file_not_named_by_a_digest_is_refused(
    local, target: str
) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt", b"a")
    planted = Path(tier_root(str(store_dir()))) / "objects" / target
    planted.parent.mkdir(parents=True)
    planted.write_bytes(b"planted")
    (project_dir(project) / "d/link").symlink_to(planted)

    res = TestClient(app).get(
        f"/projects/{project.id}/files/d/link", follow_redirects=False
    )

    assert res.status_code == 403
    assert "location" not in res.headers
    _out, z = zip_of(app, project, path="d")
    assert z.namelist() == ["d/a.txt"]


def test_a_forged_walk_state_digest_never_names_the_redirect_host(local) -> None:
    _db, project, app = local
    st = put_file(project, "d/a.html", b"<p>").stat()
    save_state(
        project_dir(project),
        st.st_mtime_ns + 10,
        {"d/a.html": [st.st_ino, st.st_size, st.st_mtime_ns, "evil.example#"]},
    )

    out = one(app, project, path="d/a.html")

    assert [e.path for e in list_workdir(project, "d")] == ["d/a.html"]
    assert out["digest"] is None
    parts = urlsplit(out["url"])
    assert re.fullmatch(r"[0-9a-z]+\.localhost:8001", parts.netloc)
    res = follow(file_host_client(), out["url"])
    assert (res.status_code, res.content) == (200, b"<p>")


def test_a_non_utf8_name_is_skipped_from_a_folder_zip(local) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt", b"aaa")
    try:
        (project_dir(project) / "d" / os.fsdecode(b"bad\xff.txt")).write_bytes(b"x")
    except OSError:
        pytest.skip("the filesystem refuses non-UTF-8 names")

    _out, z = zip_of(app, project, path="d")

    assert z.namelist() == ["d/a.txt"]


def test_the_project_root_can_be_zipped(local) -> None:
    _db, project, app = local
    put_file(project, "a.txt", b"aaa")

    _out, z = zip_of(app, project, path="")

    assert z.namelist() == ["a.txt"]


def test_equal_folders_give_equal_zip_links_and_a_change_a_new_one(local) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt", b"aaa")
    first = one(app, project, path="d", **{"as": "zip"})

    assert one(app, project, path="d", **{"as": "zip"})["url"] == first["url"]
    put_file(project, "d/a.txt", b"aaaa")
    assert one(app, project, path="d", **{"as": "zip"})["url"] != first["url"]


def test_the_zip_lives_an_hour_and_its_manifest_a_window_longer(
    local, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt")
    stored: list[int] = []
    real = file_links.put_manifest
    monkeypatch.setattr(
        file_links, "put_manifest", lambda e, ttl: (stored.append(ttl), real(e, ttl))[1]
    )

    out = one(app, project, path="d", **{"as": "zip"})

    token = urlsplit(out["url"]).path.split("/")[1]
    claims = verify(token, current().file_host_keyring, time.time())
    assert 3600 <= claims.exp - time.time() <= 5400 + 1
    assert claims.as_ == "zip"
    assert stored == [3600 + 1800]


def test_a_zip_at_a_version_holds_the_snapshot_bytes(hubenv) -> None:
    _db, project, app = hubenv
    rewrite(project, "results/small.csv", b"changed!")

    _out, z = zip_of(app, project, path="results", at="v1")

    assert sorted(z.namelist()) == ["results/big.nc", "results/small.csv"]
    assert z.read("results/small.csv") == b"abc"
    assert z.read("results/big.nc") == BIG


def test_a_zip_of_a_dangling_lazy_folder_reads_the_blob_and_carries_its_mtime(
    hubenv,
) -> None:
    _db, project, app = hubenv

    _out, z = zip_of(app, project, path="results")

    assert z.read("results/big.nc") == BIG
    assert z.getinfo("results/big.nc").date_time[0] > 1980


def test_a_zip_follows_a_directory_link_inside_the_project(local) -> None:
    _db, project, app = local
    put_file(project, "data/part1.csv", b"ab")
    put_file(project, "results/a.txt", b"aaa")
    (project_dir(project) / "results/bundle").symlink_to(project_dir(project) / "data")
    put_file(project, "real/deep/a.txt", b"aaa")
    (project_dir(project) / "alias").symlink_to(project_dir(project) / "real/deep")

    _out, z = zip_of(app, project, path="results")
    _out, aliased = zip_of(app, project, path="alias")

    assert sorted(z.namelist()) == ["results/a.txt", "results/bundle/part1.csv"]
    assert z.read("results/bundle/part1.csv") == b"ab"
    # A zipped folder that is itself a link is named by the link.
    assert aliased.namelist() == ["alias/a.txt"]


def test_a_zip_walk_runs_off_the_event_loop_and_never_uses_the_session_there(
    local, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt")
    threads: list[bool] = []
    real = file_links._zip_current_entries

    def spy(*args, **kwargs):
        threads.append(threading.current_thread() is threading.main_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(file_links, "_zip_current_entries", spy)
    one(app, project, path="d", **{"as": "zip"})

    assert threads == [False]


def test_a_version_zip_reads_its_rows_off_the_event_loop(local) -> None:
    db, project, app = local
    settings_override(mode="server")
    add_snapshot(db, project, {"d/a.txt": b"a"}, version=1)

    with captured_statements() as statements:
        out = one(app, project, path="d", at="v1", **{"as": "zip"})

    assert out["url"].endswith("/d.zip")
    reads = statements.selects_from(StorePointer.__tablename__)
    assert {e.on_loop for e in reads} == {False}


def test_a_version_zip_over_the_limit_reads_one_row_past_it(local) -> None:
    db, project, app = local
    # A limit whose successor no other bound value of the query can equal.
    settings_override(mode="server", store={"file_link_zip_max_entries": 6})
    add_snapshot(db, project, {f"d/{i}": b"x" for i in range(9)}, version=1)

    with captured_statements() as statements:
        out = one(app, project, path="d", at="v1", **{"as": "zip"})

    assert out["status"] == 413
    assert out["detail"] == "This folder has more than 6 files to zip"
    [read] = statements.selects_from(StorePointer.__tablename__)
    assert "LIMIT" in read.sql
    assert 7 in read.values


def test_hidden_files_do_not_use_up_the_limit_of_a_version_zip(local) -> None:
    db, project, app = local
    settings_override(mode="server", store={"file_link_zip_max_entries": 2})
    hidden = {f"d/.h{i}": b"h" for i in range(3)}
    rows = hidden | {"d/s/.h": b"h", "d/.g/f": b"h", "d/b\\s": b"h"}
    add_snapshot(
        db, project, rows | {"d/y": b"y", "d/z": b"z", "e/.only": b"o"}, version=1
    )

    _out, z = zip_of(app, project, path="d", at="v1")
    _out, empty = zip_of(app, project, path="e", at="v1")

    assert z.namelist() == ["d/y", "d/z"]
    assert empty.namelist() == []


def test_a_link_is_minted_for_a_reader_of_the_project_only(local) -> None:
    db, project, app = local
    put_file(project, "a.txt")
    stranger, viewer = add_user(db), add_user(db)
    add_member(db, project, viewer)

    for user, status, fragment in (
        (stranger, 404, "Project not found"),
        (viewer, 307, "/a.txt"),
    ):
        authenticate_as(app, user)
        res = TestClient(app).get(
            f"/projects/{project.id}/files/a.txt", follow_redirects=False
        )

        assert res.status_code == status
        assert fragment in (res.headers.get("location") or res.json()["detail"])


def test_the_redirect_is_a_307_to_the_file_host_naming_its_source(local) -> None:
    db, project, app = local
    put_file(project, "a b.txt", b"hello")
    run = add_run(db, project)
    client = TestClient(app)

    res = client.get(
        f"/projects/{project.id}/files/a b.txt",
        params={"as": "inline"},
        follow_redirects=False,
    )
    at_run = client.get(
        f"/projects/{project.id}/files/a b.txt",
        params={"at": f"run:{run.id}"},
        follow_redirects=False,
    )

    assert res.status_code == 307
    assert urlsplit(res.headers["location"]).path.endswith("/a%20b.txt")
    assert urlsplit(res.headers["location"]).netloc != "testserver"
    assert res.headers["x-file-source"] == "current"
    assert at_run.status_code == 307
    assert at_run.headers["x-file-source"] == "current"


def _redirect_at(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    project: Project,
    now: float,
    **q,
):
    monkeypatch.setattr(time, "time", lambda: now)
    return TestClient(app).get(
        f"/projects/{project.id}/files/results/small.csv",
        params=q,
        follow_redirects=False,
    )


@pytest.mark.parametrize(
    ("as_", "ttl_name"),
    [("download", "file_link_download_ttl"), ("inline", "file_link_inline_ttl")],
)
def test_a_version_redirect_is_cacheable_to_the_end_of_the_window(
    hubenv, monkeypatch: pytest.MonkeyPatch, as_: str, ttl_name: str
) -> None:
    _db, project, app = hubenv
    half = getattr(current().store, ttl_name) // 2
    start = (int(NOW) // half + 1) * half

    first = _redirect_at(app, monkeypatch, project, start + 0.0, at="v1", **{"as": as_})
    last = _redirect_at(
        app, monkeypatch, project, start + half - 1.0, at="v1", **{"as": as_}
    )

    assert first.headers["x-file-source"] == "version"
    assert first.headers["cache-control"] == f"private, max-age={half}"
    assert last.headers["cache-control"] == "private, max-age=1"


def test_a_redirect_to_a_current_file_or_an_error_stays_uncached(local) -> None:
    _db, project, app = local
    put_file(project, "a.txt")
    # The no-store default is the api middleware's, so mount the route under it.
    outer = FastAPI()
    outer.add_middleware(NoStoreMiddleware)
    outer.mount("/api", app)
    client = TestClient(outer)

    for path, query, status in (
        ("a.txt", {}, 307),
        ("nope.txt", {}, 404),
        ("a.txt", {"at": "x"}, 422),
    ):
        res = client.get(
            f"/api/projects/{project.id}/files/{path}",
            params=query,
            follow_redirects=False,
        )

        assert res.status_code == status
        assert res.headers["cache-control"] == NO_STORE


async def _mint(db, project, now, path="a.txt", as_="download"):
    auth = Authorized(model=project, user=None, access=None)
    return await mint_url(db, auth, path, at="", as_=as_, origin=ORIGIN, now=now)


async def test_two_mints_in_a_window_are_equal_and_the_next_window_differs(
    local,
) -> None:
    db, project, _app = local
    put_file(project, "a.txt")
    ttl = current().store.file_link_inline_ttl
    half = ttl // 2
    start = (int(NOW) // half + 1) * half

    a = await _mint(db, project, start + 1.0, as_="inline")
    b = await _mint(db, project, start + half - 1.0, as_="inline")
    c = await _mint(db, project, start + half + 1.0, as_="inline")

    assert a.url == b.url
    assert a.url != c.url
    assert a.window_end == start + half == window_end(start + 1.0, ttl)
    token = urlsplit(a.url).path.split("/")[1]
    assert verify(token, current().file_host_keyring, NOW).exp == window_exp(
        start + 1.0, ttl
    )


async def test_download_links_live_longer_than_inline(local) -> None:
    db, project, _app = local
    put_file(project, "a.txt")
    ring = current().file_host_keyring

    def exp(link) -> int:
        return verify(urlsplit(link.url).path.split("/")[1], ring, NOW).exp

    inline = await _mint(db, project, NOW, as_="text")
    down = await _mint(db, project, NOW)

    assert exp(down) > exp(inline)


async def test_an_old_plus_new_keyring_verifies_both(local) -> None:
    db, project, _app = local
    put_file(project, "a.txt")
    old = FileHostKey(kid="old", secret=SecretStr("o" * 32))
    new = FileHostKey(kid="new", secret=SecretStr("n" * 32))
    settings_override(store={"file_host_keys": [old]})
    before = await _mint(db, project, NOW)
    settings_override(store={"file_host_keys": [new, old]})
    after = await _mint(db, project, NOW)

    ring = current().file_host_keyring
    for res in (before, after):
        token = urlsplit(res.url).path.split("/")[1]
        assert verify(token, ring, NOW).filename == "a.txt"
    assert urlsplit(before.url).path.split("/")[1].startswith("old.")
    assert urlsplit(after.url).path.split("/")[1].startswith("new.")


# Server mode, the hub with a bucket.


@pytest.mark.parametrize(
    ("path", "at", "detail"),
    [
        ("results/small.csv", "v9", "No version 9"),
        ("results/other.csv", "v1", "File not found in version 1"),
    ],
)
def test_a_missing_version_or_path_in_it_is_404(
    hubenv, path: str, at: str, detail: str
) -> None:
    _db, project, app = hubenv

    out = one(app, project, path=path, at=at)

    assert out["status"] == 404
    assert detail in out["detail"]


def test_a_snapshot_blob_gone_from_every_store_is_404_blob_gone(hubenv) -> None:
    db, project, app = hubenv
    add_snapshot(db, project, {"x.bin": b"zz"}, version=2)
    digest = hashlib.sha256(b"zz").hexdigest()
    content_store().local.root.joinpath("objects", digest[:2], digest).unlink()

    out = one(app, project, path="x.bin", at="v2")

    assert (out["status"], out["code"]) == (404, ErrorCode.BLOB_GONE)


def test_a_settled_run_without_a_snapshot_is_gone(hubenv) -> None:
    db, project, app = hubenv
    run = add_live_run(db, project, RunStatus.COMPLETED)

    out = one(app, project, path="results/small.csv", at=f"run:{run.id}")

    assert (out["status"], out["code"]) == (404, ErrorCode.RUN_VERSION_GONE)
    assert out["run_id"] == str(run.id)


def test_a_run_of_another_project_is_404(hubenv) -> None:
    db, project, app = hubenv
    other = add_project(db, add_user(db))
    run = add_live_run(db, other, RunStatus.COMPLETED)

    assert (
        one(app, project, path="results/small.csv", at=f"run:{run.id}")["status"] == 404
    )


def test_a_live_run_gives_current_and_a_path_off_the_hub_is_409(hubenv) -> None:
    db, project, app = hubenv
    run = add_pypsa_eur_run(db, project)

    here = one(app, project, path="results/small.csv", at=f"run:{run.id}")
    off = one(app, project, path="results/not-yet.csv", at=f"run:{run.id}")

    assert here["size"] == 3
    host = file_host_client(app.state.file_host_origin)
    assert follow(host, here["url"]).content == b"abc"
    assert off["status"] == 409
    assert off["run_id"] == str(run.id)


def test_a_dangling_lazy_link_without_a_bucket_is_gone(
    hubenv, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project, app = hubenv
    digest = hashlib.sha256(BIG).hexdigest()
    obj = content_store().local.root / "objects" / digest[:2] / digest
    obj.unlink(missing_ok=True)
    monkeypatch.setattr(file_links, "bucket", lambda: None)

    out = one(app, project, path="results/big.nc")

    assert (out["status"], out["code"]) == (404, ErrorCode.BLOB_GONE)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_an_evicted_katalog_file_without_a_bucket_is_fetched_again(
    local, katalog: FakeKatalog, tmp_path: Path
) -> None:
    _db, project, app = local
    katalog.publish(write_run(tmp_path / "runs", "alpha"))
    settings_override(katalog={"url": katalog.url})
    index.read_index()
    data = (tmp_path / "runs" / "alpha" / "networks" / "solved_2030.nc").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    obj = local_store().local_path(digest)
    path = "katalog/alpha/networks/solved_2030.nc"
    link = project_dir(project) / path
    link.parent.mkdir(parents=True)
    link.symlink_to(obj)
    save_state(project_dir(project), 1, {path: [0, len(data), 1, digest, 0o444]})

    out = one(app, project, path=path)

    assert (out["digest"], out["size"]) == (digest, len(data))
    assert obj.read_bytes() == data


def test_a_finished_run_with_a_pending_proposal_gives_the_current_disk(hubenv) -> None:
    db, project, app = hubenv
    run = add_live_run(db, project, RunStatus.COMPLETED)
    run.delivery = RunDelivery.PENDING
    db.commit()

    out = one(app, project, path="results/small.csv", at=f"run:{run.id}")

    assert out["size"] == 3


def test_a_file_vanishing_before_its_stat_is_404(
    local, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project, app = local
    put_file(project, "out/gone.csv", b"abc")
    real = file_links.tier_blob_digest

    def vanish(target: Path) -> str | None:
        if target.name == "gone.csv":
            target.unlink()
        return real(target)

    monkeypatch.setattr(file_links, "tier_blob_digest", vanish)

    assert one(app, project, path="out/gone.csv")["status"] == 404


def test_a_zip_works_when_the_project_root_is_reached_through_a_symlink(
    local, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt", b"aaa")
    alias = tmp_path / "alias"
    alias.symlink_to(project_dir(project))
    monkeypatch.setattr(file_links, "project_dir", lambda _p: alias)

    _out, z = zip_of(app, project, path="d")

    assert z.namelist() == ["d/a.txt"]


def test_a_folder_over_the_entry_limit_is_refused_per_item(local) -> None:
    _db, project, app = local
    for i in range(3):
        put_file(project, f"d/{i}.txt")
    settings_override(store={"file_link_zip_max_entries": 2})

    res = one(app, project, path="d", **{"as": "zip"})

    assert res["status"] == 413
    assert "2" in res["detail"]


def test_a_version_is_linked_though_the_current_folder_left_the_project(
    local, tmp_path: Path
) -> None:
    db, project, app = local
    settings_override(mode="server")
    add_snapshot(db, project, {"d/a.txt": b"old"}, version=1)
    (tmp_path / "elsewhere").mkdir()
    (project_dir(project) / "d").symlink_to(tmp_path / "elsewhere")

    out = one(app, project, path="d/a.txt", at="v1")
    listed = TestClient(app).get(f"/projects/{project.id}/files", params={"at": "v1"})

    assert "url" in out, out
    assert listed.status_code == 200, listed.text


def test_an_empty_snapshot_folder_can_be_zipped(local) -> None:
    db, project, app = local
    settings_override(mode="server")
    snap = add_snapshot(db, project, {"a.txt": b"a"}, version=1)
    add_dirs(db, snap.id, "empty")
    listed = TestClient(app).get(f"/projects/{project.id}/files", params={"at": "v1"})
    assert "empty" in [e["path"] for e in listed.json()["entries"]]

    out = one(app, project, path="empty", at="v1", **{"as": "zip"})

    assert "url" in out, out


def test_the_redirect_with_an_overlong_path_is_a_client_error(local) -> None:
    _db, project, app = local

    res = TestClient(app, raise_server_exceptions=False).get(
        f"/projects/{project.id}/files/{'a' * 1025}", follow_redirects=False
    )

    assert res.status_code == 422, res.status_code


def test_a_folder_zip_reads_the_walk_state_once_per_mint(hubenv) -> None:
    _db, project, _app = hubenv
    walk = file_links._WalkState(project)
    assert "results/big.nc" in walk.entries()
    # Any second read now finds no state, and the cold file would be missing.
    (project_dir(project) / ".pypsa-app/state/walk.json").unlink()

    entries = file_links._zip_current_entries(project, "results", None, walk)

    sizes = {e.path: e.size for e in entries}
    assert sizes == {"results/big.nc": len(BIG), "results/small.csv": 3}


def test_a_current_zip_with_a_lazy_blob_gone_everywhere_is_blob_gone(hubenv) -> None:
    _db, project, app = hubenv
    digest = hashlib.sha256(BIG).hexdigest()
    store = content_store()
    local_obj = store.local.root.joinpath("objects", digest[:2], digest)
    if local_obj.exists():
        local_obj.unlink()
    store.bucket.delete_keys([f"objects/{digest}"])
    assert not store.has(digest)

    out = one(app, project, path="results", **{"as": "zip"})

    assert (out.get("status"), out.get("code")) == (404, ErrorCode.BLOB_GONE), out


def test_the_zip_manifest_outlives_its_url_at_ttl_1(local) -> None:
    _db, project, app = local
    settings_override(store={"file_link_download_ttl": 1})
    put_file(project, "d/a.txt")
    # Wall time read after monotonic and unfloored, so a second boundary crossed
    # during the mint cannot make the URL look a whole second longer-lived.
    mono_before = time.monotonic()
    before = time.time()

    out = one(app, project, path="d", **{"as": "zip"})

    token = urlsplit(out["url"]).path.split("/")[1]
    claims = verify(token, current().file_host_keyring, time.time())
    expires_at, _value = manifests._memory._items[
        manifests.MANIFEST_PREFIX + claims.source.manifest_digest
    ]
    assert expires_at - mono_before >= claims.exp - before


def test_a_bucket_error_on_a_current_zip_is_a_503(
    hubenv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from botocore.exceptions import ClientError

    _db, project, app = hubenv
    digest = hashlib.sha256(BIG).hexdigest()
    store = content_store()
    local_obj = store.local.root.joinpath("objects", digest[:2], digest)
    if local_obj.exists():
        local_obj.unlink()

    def unavailable(_digest: str) -> int | None:
        err = {"Error": {"Code": "503", "Message": "Slow Down"}}
        raise ClientError(err, "HeadObject")

    monkeypatch.setattr(store.bucket, "head_blob", unavailable)

    out = one(app, project, path="results", **{"as": "zip"})

    assert out["status"] == 503, out


def test_the_presence_heads_of_distinct_blobs_run_concurrently(
    hubenv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.filehost.manifests import ZipEntry
    from pypsa_app.backend.filehost.tokens import BlobSource

    store = content_store()
    # Each head waits for the other, so a serial loop times out.
    both = threading.Barrier(2, timeout=5)

    def head(_digest: str) -> int | None:
        both.wait()
        return 1

    monkeypatch.setattr(store.bucket, "head_blob", head)
    entries = [
        ZipEntry(f"d/{c}", 0o644, 1, 0, BlobSource(c * 64, 1)) for c in ("a", "c")
    ]

    file_links._Presence().require(entries)


def test_only_zip_links_count_against_the_expensive_limit(local) -> None:
    _db, project, app = local
    put_file(project, "d/a.txt", b"aaa")
    limit_expensive_to_one(app)
    client = TestClient(app)

    def codes(path: str, as_: str) -> list[int]:
        url = f"/projects/{project.id}/files/{path}"
        return [
            client.get(url, params={"as": as_}, follow_redirects=False).status_code
            for _ in range(2)
        ]

    assert codes("d/a.txt", "download") == [307, 307]
    assert codes("d", "zip") == [307, 429]
    assert codes("d/a.txt", "download") == [307, 307]


@pytest.mark.parametrize("swapped", ["out/kept.csv", "out"], ids=["leaf", "parent"])
def test_a_file_swapped_for_a_link_while_its_link_is_made_is_404(
    local, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, swapped: str
) -> None:
    _db, project, app = local
    put_file(project, "out/kept.csv", b"abc")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.csv").write_bytes(b"secret")
    real = os.open

    def swap_then_open(path: Any, *args: Any, **kwargs: Any) -> int:
        leaf = project_dir(project) / swapped
        # The opener starts at `/`, after the path was resolved and checked.
        if str(path) == "/" and not leaf.is_symlink():
            leaf.rename(tmp_path / "aside")
            leaf.symlink_to(outside if leaf.name == "out" else outside / "kept.csv")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_then_open)

    out = one(app, project, path="out/kept.csv")

    assert out["status"] == 404
    assert "url" not in out
