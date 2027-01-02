"""Attaching a Katalog run to a project, from the fake Katalog."""

from __future__ import annotations

import copy
import dataclasses
import io
import json
import os
import shutil
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from botocore.exceptions import EndpointConnectionError
from sqlalchemy import select

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Project, ProjectRole, User
from pypsa_app.backend.services.katalog import attach, attached
from pypsa_app.backend.services.katalog.attached import Standing
from pypsa_app.backend.services.katalog.index import read_index
from pypsa_app.backend.services.katalog.publish import clean
from pypsa_app.backend.services.networks import reconcile
from pypsa_app.backend.services.networks.scan import list_networks, scan
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.projects.source import ensure_source
from pypsa_app.backend.services.runs.live import RunInProgressError
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.services.study.checks.reference import resolve_reference
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import local_store, project_dir
from pypsa_app.backend.workdir.record import RECORD_SUFFIX
from pypsa_app.backend.workdir.tree import resolve_visible
from runner.plugin.pypsa_app_snapshot import StoreError
from runner.plugin.pypsa_app_snapshot._site import materialise_site, propose
from tests.support.git import git
from tests.support.katalog import FakeKatalog, age_copy, write_run
from tests.support.settings import settings_override
from tests.support.users import add_project, editor_access
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

MODEL = "pypsa-eur"
FIRST = "networks/solved_2030.nc"
SECOND = "networks/solved_2040.nc"
RECORD = "networks/solved_2030.record"
BASE = "katalog/alpha"
BOTH_MODES = pytest.mark.parametrize("mode", ["local", "server"])


@pytest.fixture(autouse=True)
def _configured(db: Session, katalog: FakeKatalog) -> None:
    settings_override(katalog={"url": katalog.url})


@pytest.fixture
def project(db: Session) -> Project:
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    project.model_id = MODEL
    db.commit()
    return project


@pytest.fixture(scope="module")
def kept(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Where the module keeps what it published, since converting is slow."""
    return tmp_path_factory.mktemp("kept")


@pytest.fixture
def alpha(katalog: FakeKatalog, tmp_path: Path, kept: Path) -> Path:
    """The published run `alpha` with two horizons."""
    entry = write_run(tmp_path / "v1", "alpha", horizons=(2030, 2040))
    katalog.publish_kept(entry, kept / "v1")
    return entry


def attach_run(db: Session, project: Project, *args, **kwargs):
    return attach.attach_run(db, editor_access(project), *args, **kwargs)


def init_repo(project: Project) -> Path:
    root = project_dir(project)
    root.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=root)
    (root / "README").write_text("x\n")
    git("add", "README", cwd=root)
    git("commit", "-qm", "init", cwd=root)
    return root


@pytest.fixture
def next_version(
    katalog: FakeKatalog, tmp_path: Path, alpha: Path, kept: Path
) -> Callable[..., Path]:
    """Publish version 2 of `alpha`, called before anything else changes the bucket."""

    def publish(horizons: tuple[int, ...] = (2030, 2040)) -> Path:
        entry = write_run(tmp_path / "v2", "alpha", horizons=horizons, version=2)
        name = "-".join(["v2", *map(str, horizons)])
        katalog.publish_kept(entry, kept / name, reason="solved again")
        age_copy(settings.data_dir_path)
        return entry

    return publish


def source(tmp_path: Path, file: str, version: int = 1) -> bytes:
    return (tmp_path / f"v{version}" / "alpha" / file).read_bytes()


def states(db: Session, project: Project) -> dict[str, str]:
    return {e.path: e.state for e in list_networks(db, project).data}


def snapshot_paths(project: Project) -> set[str]:
    assert hub.publish_project(project.id).version is not None
    store = hub.HubStore(new_session, durable_tier(), project.id)
    return {f.path for f in store.snapshot(None).files}


def evict() -> None:
    """Drop every object of the disk store, as the site sweep does."""
    shutil.rmtree(local_store().root / "objects")


@BOTH_MODES
def test_attach_places_the_run_with_ready_records(
    db: Session, project: Project, alpha: Path, tmp_path: Path, mode: str
) -> None:
    root = init_repo(project)

    result = attach_run(db, project, "alpha")

    records = [f"{BASE}/{RECORD}", f"{BASE}/networks/solved_2040.record"]
    networks = [f"{BASE}/{FIRST}", f"{BASE}/{SECOND}"]
    assert sorted(result.placed) == sorted([*records, *networks])
    assert (result.run, result.version, result.standing) == (
        "alpha",
        1,
        Standing.CURRENT,
    )
    assert (result.present, result.converting, result.note) == ([], [], None)
    for file in (FIRST, SECOND):
        assert (root / BASE / file).is_symlink()
        assert (root / BASE / file).read_bytes() == source(tmp_path, file)
    assert not (root / BASE / RECORD).is_symlink()
    assert (root / BASE / RECORD / "manifest.json").is_symlink()
    assert states(db, project) == dict.fromkeys(records, "ready")
    assert queue.open_job(db, "reconcile", project.id) is None
    for name in ("entry.yaml", "config.yaml"):
        path = root / BASE / name
        assert not path.is_symlink()
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
    config = yaml.safe_load((root / BASE / "config.yaml").read_text())
    assert config == {"planning_horizons": [2030, 2040]}
    held = attached.attached_run(root, "alpha")
    assert held is not None
    assert (held.run.title, sorted(held.files)) == ("Run alpha", [FIRST, SECOND])
    assert [a.run.id for a in attached.attached_runs(root)] == ["alpha"]
    assert git("status", "--porcelain", cwd=root) == ""


def test_an_attach_downloads_over_one_connection(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    read_index()
    katalog.requests.clear()
    katalog.connections.clear()

    attach_run(db, project, "alpha")

    assert len(katalog.requests) > 1
    assert len(katalog.connections) == 1


def test_a_project_without_a_workdir_gets_one(db: Session, alpha: Path) -> None:
    project = Project(name="bare", model_id=MODEL)
    db.add(project)
    db.commit()
    assert not project_dir(project).exists()

    attach_run(db, project, "alpha")

    assert (project_dir(project) / BASE / FIRST).is_file()


def test_one_file_then_the_same_again_then_a_second(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    root = project_dir(project)

    first = attach_run(db, project, "alpha", [FIRST])

    assert sorted(first.placed) == [f"{BASE}/{FIRST}", f"{BASE}/{RECORD}"]
    assert not (root / BASE / SECOND).exists()

    katalog.requests.clear()
    again = attach_run(db, project, "alpha", [FIRST])

    assert again.placed == []
    assert sorted(again.present) == [f"{BASE}/{FIRST}", f"{BASE}/{RECORD}"]
    assert [r for r in katalog.requests if r.startswith("/objects/")] == []

    second = attach_run(db, project, "alpha", [SECOND])

    assert f"{BASE}/{SECOND}" in second.placed
    assert f"{BASE}/{FIRST}" not in second.placed
    held = attached.attached_run(root, "alpha")
    assert sorted(held.files) == [FIRST, SECOND]


def test_a_viewer_is_refused(db: Session, project: Project, alpha: Path) -> None:
    viewer = editor_access(project, role=ProjectRole.VIEWER)

    with pytest.raises(ForbiddenError):
        attach.attach_run(db, viewer, "alpha")

    assert not (project_dir(project) / "katalog").exists()


def test_a_live_run_refuses(db: Session, project: Project, alpha: Path) -> None:
    add_live_run(db, project)

    with pytest.raises(RunInProgressError):
        attach_run(db, project, "alpha")

    assert not (project_dir(project) / "katalog").exists()


def test_a_run_that_starts_during_the_download_refuses(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    project_id = project.id
    started: list[str] = []

    def start_run(path: str) -> None:
        if path.startswith("/objects/") and not started:
            started.append(path)
            with new_session() as other:
                add_live_run(other, other.get(Project, project_id))

    katalog.on_request = start_run

    with pytest.raises(RunInProgressError):
        attach_run(db, project, "alpha")

    assert started
    assert not (project_dir(project) / "katalog").exists()


@pytest.mark.parametrize(
    ("run_id", "files", "error", "words"),
    [
        ("alpha", ["networks/solved.h5"], UnprocessableError, FIRST),
        ("alpha", ["networks/other.nc"], UnprocessableError, SECOND),
        ("alpha", [], UnprocessableError, FIRST),
        ("nope", None, NotFoundError, "nope"),
        ("../alpha", None, NotFoundError, "alpha"),
    ],
    ids=["hdf5", "unknown-file", "no-file", "unknown-run", "path-as-run"],
)
def test_a_wrong_selection_is_refused(
    db: Session, project: Project, alpha: Path, run_id, files, error, words
) -> None:
    with pytest.raises(error, match=words):
        attach_run(db, project, run_id, files)

    assert not (project_dir(project) / "katalog").exists()


@pytest.mark.parametrize("mode", ["server"])
def test_a_failed_upload_does_not_name_its_url(
    db: Session, project: Project, alpha: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def put_part(url: str, *_args: object) -> None:
        msg = f"PUT {url}: unexpected status 503"
        raise StoreError(msg)

    publish = sys.modules["runner.plugin.pypsa_app_snapshot._publish"]
    monkeypatch.setattr(publish, "put_part", put_part)

    with pytest.raises(UnavailableError, match="could not be stored") as raised:
        attach_run(db, project, "alpha")

    assert "http" not in raised.value.detail
    assert not (project_dir(project) / "katalog").exists()


def test_a_run_of_another_model_and_a_draft_are_refused(
    db: Session, project: Project, katalog: FakeKatalog, tmp_path: Path
) -> None:
    katalog.publish(write_run(tmp_path / "v1", "alpha"))
    index = json.loads(katalog.bucket.get_bytes("index.json"))
    index["runs"].append(index["runs"][0] | {"id": "draft", "files": []})
    katalog.serve_index(json.dumps(index).encode())

    with pytest.raises(UnprocessableError, match="draft"):
        attach_run(db, project, "draft")
    project.model_id = None
    db.commit()
    with pytest.raises(UnprocessableError, match=MODEL):
        attach_run(db, project, "alpha")


def test_the_katalog_turned_off_is_refused(db: Session, project: Project) -> None:
    settings_override(katalog={"url": ""})

    with pytest.raises(UnavailableError, match="turned off"):
        attach_run(db, project, "alpha")


def test_a_stale_record_format_is_converted_from_its_network(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    index = json.loads(katalog.bucket.get_bytes("index.json"))
    for file in index["runs"][0]["files"]:
        file["record"]["format"] -= 1
    katalog.serve_index(json.dumps(index).encode())

    result = attach_run(db, project, "alpha", [FIRST])

    assert result.converting == [f"{BASE}/{FIRST}"]
    assert result.placed == [f"{BASE}/{FIRST}"]
    assert queue.open_job(db, "reconcile", project.id) is not None
    assert not (project_dir(project) / BASE / RECORD).exists()

    reconcile.reconcile(project)

    assert states(db, project) == {f"{BASE}/{RECORD}": "ready"}
    again = attach_run(db, project, "alpha", [FIRST])
    assert (again.placed, again.converting) == ([], [])
    assert not (project_dir(project) / BASE / RECORD / "manifest.json").is_symlink()


@pytest.mark.parametrize("mode", ["server"])
def test_a_record_converted_here_survives_a_rebuild(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    index = json.loads(katalog.bucket.get_bytes("index.json"))
    for file in index["runs"][0]["files"]:
        file["record"]["format"] -= 1
    katalog.serve_index(json.dumps(index).encode())
    attach_run(db, project, "alpha", [FIRST])
    reconcile.reconcile(project)
    snapshot_paths(project)
    shutil.rmtree(project_dir(project))
    hub.ensure_current(project.id)

    again = attach_run(db, project, "alpha", [FIRST])

    assert (again.placed, again.converting) == ([], [])


@pytest.mark.parametrize("mode", ["server"])
def test_an_evicted_file_of_a_withdrawn_run_still_opens(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog, tmp_path: Path
) -> None:
    attach_run(db, project, "alpha")
    paths = snapshot_paths(project)
    assert {f"{BASE}/{FIRST}", f"{BASE}/{RECORD}/manifest.json"} <= paths
    assert {f"{BASE}/entry.yaml", f"{BASE}/config.yaml"} <= paths
    run = read_index().index.run("alpha")
    evict()
    katalog.withdraw("alpha", "wrong costs")
    for obj in run.objects():
        katalog.drop_object(obj.sha256)

    listing = scan(db, project, live=False)

    assert listing.orphans == []
    reconcile.reconcile(project)
    assert (project_dir(project) / BASE / RECORD).is_dir()
    opened = resolve_visible(project, f"{BASE}/{FIRST}", must_exist=True)
    assert opened.read_bytes() == source(tmp_path, FIRST)


@pytest.mark.parametrize("mode", ["server"])
def test_a_rebuilt_workdir_still_holds_the_run(
    db: Session, project: Project, alpha: Path
) -> None:
    attach_run(db, project, "alpha")
    snapshot_paths(project)
    root = project_dir(project)
    shutil.rmtree(root)
    hub.ensure_current(project.id)
    evict()

    held = attached.attached_run(root, "alpha")

    assert held is not None
    assert sorted(held.files) == [FIRST, SECOND]
    again = attach_run(db, project, "alpha")
    assert again.placed == []


@pytest.mark.parametrize("mode", ["server"])
def test_an_entry_the_bucket_cannot_deliver_now_is_unavailable(
    db: Session, project: Project, alpha: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attach_run(db, project, "alpha")
    snapshot_paths(project)
    root = project_dir(project)
    shutil.rmtree(root)
    hub.ensure_current(project.id)
    evict()

    def down(**_kwargs: object) -> None:
        raise EndpointConnectionError(endpoint_url="http://bucket")

    monkeypatch.setattr(bucket()._client, "head_object", down)

    with pytest.raises(UnavailableError, match="alpha"):
        attached.attached_runs(root)
    reference = resolve_reference("alpha", MODEL, root)
    assert (reference.run, reference.checked) == (None, False)


@pytest.mark.parametrize("mode", ["server"])
def test_a_run_site_leaves_the_folder_dangling_and_keeps_it(
    db: Session, project: Project, alpha: Path, tmp_path: Path
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    paths = snapshot_paths(project)
    site, tier = tmp_path / "site", tmp_path / "sitetier"
    site.mkdir()
    store = hub.HubStore(new_session, durable_tier(), project.id)

    materialise_site(site, tier, store, lazy=[f"*{RECORD_SUFFIX}", "katalog"])

    for path in (f"{BASE}/{FIRST}", f"{BASE}/entry.yaml"):
        assert (site / path).is_symlink()
        assert not (site / path).exists()
    proposal = propose(
        site, tier, tmp_path / "control", run_id="r1", project_id=str(project.id)
    )
    assert paths <= {f["path"] for f in json.loads(proposal.read_text())["files"]}


@pytest.mark.parametrize("mode", ["server"])
def test_a_later_fill_keeps_the_attached_files(alpha: Path, unfilled_env) -> None:
    db, _user, project = unfilled_env
    project.model_id = MODEL
    db.commit()

    attach_run(db, project, "alpha", [FIRST])

    names = {p.name for p in project_dir(project).iterdir()}
    assert names - {".pypsa-app"} == {"katalog"}
    assert ensure_source(project.id)
    held = attached.attached_run(project_dir(project), "alpha")
    assert held.files == [FIRST]


def copy_links(root: Path) -> None:
    """Turn every link into a copy, as a registered folder gets its snapshots."""
    for path in [p for p in root.rglob("*") if p.is_symlink()]:
        data = path.read_bytes()
        path.unlink()
        path.write_bytes(data)


def test_copies_of_the_files_count_as_attached(
    db: Session,
    project: Project,
    alpha: Path,
    tmp_path: Path,
    next_version: Callable[..., Path],
) -> None:
    root = project_dir(project)
    attach_run(db, project, "alpha")
    copy_links(root)

    held = attached.attached_run(root, "alpha")
    again = attach_run(db, project, "alpha")

    assert sorted(held.files) == [FIRST, SECOND]
    assert again.placed == []

    next_version(horizons=(2030,))
    attach_run(db, project, "alpha", [FIRST], replace=True)

    assert (root / BASE / FIRST).read_bytes() == source(tmp_path, FIRST, 2)
    assert not (root / BASE / SECOND).exists()
    assert not (root / BASE / "networks/solved_2040.record").exists()
    assert states(db, project) == {f"{BASE}/{RECORD}": "ready"}


def test_an_edited_copy_is_the_users_own(
    db: Session, project: Project, alpha: Path
) -> None:
    root = project_dir(project)
    attach_run(db, project, "alpha", [FIRST])
    copy_links(root)
    network = root / BASE / FIRST
    edited = network.read_bytes()[:-1] + b"?"
    network.write_bytes(edited)

    assert attached.attached_run(root, "alpha").files == []
    with pytest.raises(ConflictError, match=FIRST):
        attach_run(db, project, "alpha", [FIRST])
    assert network.read_bytes() == edited


def test_an_outdated_version_is_reported_and_kept(
    db: Session,
    project: Project,
    alpha: Path,
    tmp_path: Path,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    next_version()

    result = attach_run(db, project, "alpha")

    assert (result.version, result.standing) == (1, Standing.OUTDATED)
    assert (result.placed, result.note) == ([], "solved again")
    assert sorted(result.present) == [f"{BASE}/{FIRST}", f"{BASE}/{RECORD}"]
    root = project_dir(project)
    assert (root / BASE / FIRST).read_bytes() == source(tmp_path, FIRST)
    with pytest.raises(ConflictError, match="replace"):
        attach_run(db, project, "alpha", [SECOND])
    assert not (root / BASE / SECOND).exists()


def test_replace_swaps_the_version_and_keeps_the_selection(
    db: Session,
    project: Project,
    alpha: Path,
    tmp_path: Path,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    next_version()

    result = attach_run(db, project, "alpha", replace=True)

    root = project_dir(project)
    assert (result.version, result.standing) == (2, Standing.CURRENT)
    assert sorted(result.placed) == [f"{BASE}/{FIRST}", f"{BASE}/{RECORD}"]
    assert (root / BASE / FIRST).read_bytes() == source(tmp_path, FIRST, 2)
    assert not (root / BASE / SECOND).exists()
    held = attached.attached_run(root, "alpha")
    assert (held.run.version, held.files) == (2, [FIRST])
    assert states(db, project) == {f"{BASE}/{RECORD}": "ready"}


def test_replace_removes_a_version_the_index_no_longer_names(
    db: Session,
    project: Project,
    alpha: Path,
    katalog: FakeKatalog,
    tmp_path: Path,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha")
    next_version(horizons=(2030,))
    clean(katalog.bucket, now=datetime.now(UTC) + timedelta(31), dry_run=False)
    assert [r.objects for r in read_index().index.retired] == [[]]

    attach_run(db, project, "alpha", [FIRST], replace=True)

    root = project_dir(project)
    assert (root / BASE / FIRST).read_bytes() == source(tmp_path, FIRST, 2)
    assert not (root / BASE / SECOND).is_symlink()
    assert not (root / BASE / "networks/solved_2040.record").exists()


@pytest.mark.parametrize("mode", ["server"])
@pytest.mark.parametrize("rebuilt", [False, True], ids=["in-place", "rebuilt"])
def test_replace_stores_the_record_that_follows_one_converted_here(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog, *, rebuilt: bool
) -> None:
    index = json.loads(katalog.bucket.get_bytes("index.json"))
    newer = copy.deepcopy(index)
    newer["runs"][0]["version"] = 2
    for file in index["runs"][0]["files"]:
        file["record"]["format"] -= 1
    katalog.serve_index(json.dumps(index).encode())
    attach_run(db, project, "alpha", [FIRST])
    reconcile.reconcile(project)
    if rebuilt:
        snapshot_paths(project)
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        evict()
    katalog.serve_index(json.dumps(newer).encode())
    age_copy(settings.data_dir_path)

    result = attach_run(db, project, "alpha", [FIRST], replace=True)

    assert f"{BASE}/{RECORD}" in result.placed
    parts = list((project_dir(project) / BASE / RECORD).rglob("*"))
    assert [p.name for p in parts if p.is_symlink() and not p.exists()] == []
    assert states(db, project) == {f"{BASE}/{RECORD}": "ready"}
    evict()
    for part in newer["runs"][0]["files"][0]["record"]["files"]:
        assert bucket().head_blob(part["sha256"]) is not None


def test_replace_removes_what_the_new_version_has_not(
    db: Session,
    project: Project,
    alpha: Path,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha")
    next_version(horizons=(2030,))

    with pytest.raises(UnprocessableError, match=FIRST):
        attach_run(db, project, "alpha", replace=True)
    attach_run(db, project, "alpha", [FIRST], replace=True)

    root = project_dir(project)
    assert not (root / BASE / SECOND).is_symlink()
    assert not (root / BASE / "networks/solved_2040.record").exists()


def test_an_attach_without_its_entry_is_repaired(
    db: Session,
    project: Project,
    alpha: Path,
    tmp_path: Path,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    root = project_dir(project)
    (root / BASE / "entry.yaml").unlink()
    next_version()
    assert attached.attached_run(root, "alpha") is None

    attach_run(db, project, "alpha", [FIRST])

    assert (root / BASE / FIRST).read_bytes() == source(tmp_path, FIRST, 2)
    assert states(db, project) == {f"{BASE}/{RECORD}": "ready"}


def test_a_withdrawn_run_is_refused_with_its_reason(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    katalog.withdraw("alpha", "wrong costs")

    with pytest.raises(ConflictError, match="wrong costs"):
        attach_run(db, project, "alpha")


def test_an_attached_withdrawn_run_is_reported(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    katalog.withdraw("alpha", "wrong costs")
    age_copy(settings.data_dir_path)

    result = attach_run(db, project, "alpha")

    assert (result.standing, result.note) == (Standing.WITHDRAWN, "wrong costs")
    assert result.placed == []
    for kwargs in ({"replace": True}, {"files": [SECOND]}):
        with pytest.raises(ConflictError, match="wrong costs"):
            attach_run(db, project, "alpha", **kwargs)


def test_an_attached_superseded_run_withdrawn_later_is_withdrawn(
    db: Session,
    project: Project,
    alpha: Path,
    katalog: FakeKatalog,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    next_version()
    katalog.withdraw("alpha", "wrong costs")

    result = attach_run(db, project, "alpha")

    assert (result.version, result.standing) == (1, Standing.WITHDRAWN)
    assert result.note == "wrong costs"


@pytest.mark.parametrize(
    "path",
    [FIRST, f"{RECORD}/manifest.json", "entry.yaml", "config.yaml"],
    ids=["network", "record", "entry", "config"],
)
def test_a_users_own_file_stays(
    db: Session, project: Project, alpha: Path, path: str
) -> None:
    own = project_dir(project) / BASE / path
    own.parent.mkdir(parents=True)
    own.write_text("mine")

    with pytest.raises(ConflictError, match="alpha"):
        attach_run(db, project, "alpha")

    assert own.read_text() == "mine"
    assert [p for p in (project_dir(project) / BASE).rglob("*") if p.is_symlink()] == []


@pytest.mark.parametrize("mode", ["server"])
@pytest.mark.parametrize(
    "path",
    [FIRST, RECORD, f"{RECORD}/manifest.json", "entry.yaml", "config.yaml"],
    ids=["network", "record-file", "record", "entry", "config"],
)
def test_a_users_own_file_stays_after_a_rebuild(
    db: Session, project: Project, alpha: Path, path: str
) -> None:
    own = project_dir(project) / BASE / path
    own.parent.mkdir(parents=True)
    own.write_text("mine")
    snapshot_paths(project)
    shutil.rmtree(project_dir(project))
    hub.ensure_current(project.id)
    assert own.is_symlink()

    with pytest.raises(ConflictError, match="alpha"):
        attach_run(db, project, "alpha")

    assert own.read_text() == "mine"


@pytest.mark.parametrize("name", ["entry.yaml", "config.yaml"])
def test_a_users_own_read_only_file_stays(
    db: Session, project: Project, alpha: Path, name: str
) -> None:
    own = project_dir(project) / BASE / name
    own.parent.mkdir(parents=True)
    own.write_text("mine")
    own.chmod(0o444)

    with pytest.raises(ConflictError, match=name):
        attach_run(db, project, "alpha")

    assert own.read_text() == "mine"


@pytest.mark.parametrize("name", ["entry.yaml", "config.yaml"])
def test_a_users_own_file_is_not_read_whole(
    db: Session,
    project: Project,
    alpha: Path,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = project_dir(project) / BASE / name
    own.parent.mkdir(parents=True)
    own.write_text("mine")

    class Bounded(io.BufferedReader):
        def read(self, size: int | None = -1) -> bytes:
            assert size is not None
            assert size >= 0, "read whole"
            return super().read(size)

    real, inode = io.open, own.stat().st_ino
    guarded: list[str] = []

    # `os.fdopen` and `Path.read_bytes` both open through `io.open`.
    def bounded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        opened = real(file, *args, **kwargs)
        if os.fstat(opened.fileno()).st_ino != inode:
            return opened
        guarded.append(name)
        return Bounded(opened.detach())

    monkeypatch.setattr(io, "open", bounded_open)

    with pytest.raises(ConflictError, match=name):
        attach_run(db, project, "alpha")
    assert guarded, "read past the guard"


def test_a_readable_entry_dumped_otherwise_is_the_apps_own(
    db: Session, project: Project, alpha: Path
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    entry = project_dir(project) / BASE / "entry.yaml"
    text = entry.read_text()
    entry.unlink()
    entry.write_text("# dumped by a later app\n" + text)
    entry.chmod(0o444)

    attach_run(db, project, "alpha", [SECOND])

    held = attached.attached_run(project_dir(project), "alpha")
    assert sorted(held.files) == [FIRST, SECOND]


@BOTH_MODES
def test_a_replace_cut_short_leaves_nothing_behind(
    db: Session,
    project: Project,
    alpha: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    next_version: Callable[..., Path],
) -> None:
    attach_run(db, project, "alpha")
    next_version(horizons=(2030,))
    folder = project_dir(project) / BASE

    unlink = Path.unlink

    def cut(path: Path, *, missing_ok: bool = False) -> None:
        if path.is_symlink():
            raise OSError
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", cut)
        with pytest.raises(OSError):  # noqa: PT011
            attach_run(db, project, "alpha", [FIRST], replace=True)
    db.rollback()
    mine = tmp_path / "mine"
    mine.write_text("mine")
    digest = local_store().put(mine)
    own = folder / "networks" / "own.nc"
    own.symlink_to(local_store().local_path(digest).absolute())

    attach_run(db, project, "alpha", [FIRST])

    assert not (folder / SECOND).is_symlink()
    assert not (folder / "networks/solved_2040.record").exists()
    assert own.is_symlink()


@pytest.mark.parametrize(
    "plant",
    [
        "garbage",
        "outside",
        "alias",
        "oversized",
        "bool",
        "timestamp",
        "int",
        "nul",
        "float",
        "base-60",
    ],
)
def test_an_unreadable_entry_is_not_attached(
    db: Session, project: Project, alpha: Path, tmp_path: Path, plant: str
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    entry = project_dir(project) / BASE / "entry.yaml"
    text = entry.read_text()
    entry.unlink()
    if plant == "garbage":
        entry.write_text("{")
    elif plant == "outside":
        (tmp_path / "elsewhere.yaml").write_text(text)
        entry.symlink_to(tmp_path / "elsewhere.yaml")
    elif plant == "alias":
        entry.write_text(text + "extra: &a [1]\nagain: *a\n")
    elif plant in ("bool", "timestamp"):
        entry.write_text(f"id: !!{plant} x\n")
    elif plant == "int":
        entry.write_text("id: !!int ''\n")
    elif plant == "float":
        entry.write_text(f"id: {'1:' * 200}1.0\n")
    elif plant == "base-60":
        # Readable otherwise, as an unknown key is ignored.
        entry.write_text(text + "extra: 1:30\n")
    elif plant == "nul":
        entry.write_text(text.replace(f"path: {FIRST}", 'path: "a\\0/b.nc"'))
        assert "\\0" in entry.read_text()
    else:
        entry.write_text(text + "#" * (1 << 20))

    assert attached.attached_run(project_dir(project), "alpha") is None
    assert attached.attached_runs(project_dir(project)) == []


def test_standing_without_an_index_is_unknown(
    db: Session, project: Project, alpha: Path, katalog: FakeKatalog
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    held = attached.attached_run(project_dir(project), "alpha")
    view = read_index()

    assert attached.standing(held, view) == (Standing.CURRENT, None)
    empty = view.index.model_copy(update={"runs": [], "retired": []})
    unlisted = attached.standing(held, dataclasses.replace(view, index=empty))
    assert unlisted[0] is Standing.UNLISTED
    settings_override(katalog={"url": ""})
    off = read_index()
    assert attached.standing(held, off) == (Standing.UNKNOWN, off.note)


def test_an_attached_run_behind_a_link_inside_the_project_keeps_its_files(
    db: Session, project: Project, alpha: Path, tmp_path: Path
) -> None:
    attach_run(db, project, "alpha", [FIRST])
    root = project_dir(project)
    (root / "katalog").rename(root / "kept")
    (root / "katalog").symlink_to("kept")
    # A copy, as a registered folder gets from a snapshot.
    (root / BASE / FIRST).unlink()
    (root / BASE / FIRST).write_bytes(source(tmp_path, FIRST))

    held = attached.attached_run(root, "alpha")

    assert held is not None
    assert held.files == [FIRST]
