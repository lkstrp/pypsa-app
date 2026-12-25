"""Snapshot publish and read over moto, under a run token and a session."""

import hashlib
import json
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, timedelta

import boto3
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Run,
    RunStatus,
    StorePendingUpload,
    StoreSnapshot,
    WorkflowTemplate,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.store import (
    SnapshotEntry,
    SnapshotFile,
    SnapshotPublish,
)
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store import snapshots
from pypsa_app.backend.services.store.snapshots import commit_proposal
from runner.plugin.pypsa_app_snapshot import FileRow, Header
from tests.backend.api.routes.store.helpers import NAME
from tests.support.hubstore import pending
from tests.support.users import add_member, add_user, authenticate_as


@pytest.fixture
def cap_files(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Lower the snapshot file cap, from the call on."""

    def cap(limit: int) -> None:
        monkeypatch.setattr(snapshots, "MAX_SNAPSHOT_FILES", limit)

    return cap


@pytest.fixture
def project(db: Session) -> Project:
    p = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(p)
    db.commit()
    return p


def _token(
    db: Session,
    project: Project,
    *,
    status: RunStatus = RunStatus.RUNNING,
    published: bool | None = None,
    created_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> tuple[dict[str, str], uuid.UUID]:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=status,
        published=published,
        created_at=created_at or utcnow(),
        completed_at=completed_at,
    )
    db.add(run)
    db.commit()
    token = mint_run_token(db, run.id)
    db.commit()
    return {"Authorization": f"Bearer {token}"}, run.id


@pytest.fixture
def auth(db: Session, project: Project) -> dict[str, str]:
    return _token(db, project)[0]


@pytest.fixture
def editor(app: FastAPI, db: Session, project: Project) -> dict[str, str]:
    """An editor session: a request without a bearer header resolves to it."""
    user = add_user(db)
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    return {}


def _put_blob(data: bytes) -> tuple[str, int]:
    digest = hashlib.sha256(data).hexdigest()
    boto3.client("s3", region_name="us-east-1").put_object(
        Bucket=NAME, Key=f"objects/{digest}", Body=data
    )
    return digest, len(data)


def _entry(path: str, data: bytes) -> dict[str, object]:
    digest, size = _put_blob(data)
    return {"path": path, "hash": digest, "size": size, "mtime_ns": 5, "mode": 420}


def _body(version: int, files: list[dict[str, object]], **kw: object) -> dict:
    return {
        "version": version,
        "bundle_hash": None,
        "refs_digest": "a" * 64,
        "origin_url": None,
        "pinned_ref": None,
        "run_id": None,
        "message_id": None,
        "cause": "upload",
        "files": files,
        **kw,
    }


def _url(project: Project, tail: str = "") -> str:
    return f"/store/projects/{project.id}/snapshots{tail}"


def test_first_publish_creates_version_one_rows_and_index(
    client: TestClient,
    bkt: Bucket,
    db: Session,
    project: Project,
    editor: dict[str, str],
) -> None:
    files = [_entry("a.txt", b"a"), _entry("d/b.txt", b"bb")]

    res = client.post(_url(project), json=_body(1, files), headers=editor)

    assert res.status_code == 200
    assert res.json() == {
        "version": 1,
        "written": True,
        "merged": False,
        "conflicts": [],
    }
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == 1
    header = db.scalar(select(StoreSnapshot))
    assert (header.version, header.cause.value) == (1, "upload")
    raw = bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json")
    assert raw is not None
    doc = json.loads(raw)
    assert doc["version"] == 1
    assert [f["path"] for f in doc["files"]] == ["a.txt", "d/b.txt"]
    current = client.get(_url(project, "/current"), headers=editor).json()
    assert current["version"] == 1
    assert sorted(f["path"] for f in current["files"]) == ["a.txt", "d/b.txt"]


def test_identical_republish_is_not_written(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    body = _body(1, [_entry("a", b"a")])
    client.post(_url(project), json=body, headers=editor)

    same_version = client.post(_url(project), json=body, headers=editor)
    next_version = client.post(
        _url(project), json={**body, "version": 2}, headers=editor
    )

    assert same_version.json() == {
        "version": 1,
        "written": False,
        "merged": False,
        "conflicts": [],
    }
    assert next_version.json() == {
        "version": 1,
        "written": False,
        "merged": False,
        "conflicts": [],
    }
    assert client.get(_url(project, "/2"), headers=editor).status_code == 404


GHOST = "c" * 64


def test_an_editor_session_publishes(
    client: TestClient, app: FastAPI, db: Session, project: Project
) -> None:
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = client.post(_url(project), json=_body(1, [_entry("a", b"a")]))

    assert res.json() == {
        "version": 1,
        "written": True,
        "merged": False,
        "conflicts": [],
    }


def test_an_editor_session_uploads_with_a_body_project(
    client: TestClient, app: FastAPI, db: Session, project: Project
) -> None:
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    digest = hashlib.sha256(b"x").hexdigest()

    ok = client.post(
        "/store/uploads",
        json={"hash": digest, "size": 1, "project_id": str(project.id)},
    )

    assert ok.json()["state"] == "single"


def test_a_snapshot_blob_is_downloadable_through_objects(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    client.post(_url(project), json=_body(1, [entry]), headers=editor)

    res = client.get(f"/store/objects/{entry['hash']}")

    assert res.status_code == 307


def test_a_snapshot_bundle_is_downloadable_through_objects(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    bundle, _size = _put_blob(b"git bundle bytes")
    posted = client.post(
        _url(project), json=_body(1, [entry], bundle_hash=bundle), headers=editor
    )
    assert posted.status_code == 200

    res = client.get(f"/store/objects/{bundle}")

    assert res.status_code == 307


def test_a_snapshot_names_the_templates_bundle_as_the_base_of_its_own(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    own, _size = _put_blob(b"thin bundle")
    base, _size = _put_blob(b"template bundle")
    entry = _entry("a", b"payload")
    client.post(_url(project), json=_body(1, [entry], bundle_hash=own), headers=editor)

    def current() -> dict:
        return client.get(_url(project, "/current"), headers=editor).json()

    assert current()["base_bundle_hash"] is None

    holder = Project(name="holder", snapshot_version=1)
    db.add(holder)
    db.flush()
    db.add(
        StoreSnapshot(
            project_id=holder.id,
            version=1,
            bundle_hash=base,
            refs_digest="b" * 64,
            base_version=0,
            cause="template",
        )
    )
    template = WorkflowTemplate(
        model_id="m",
        commit="1" * 40,
        pinned_ref="v1",
        project_id=holder.id,
        version=1,
    )
    db.add(template)
    db.flush()
    project.template_id = template.id
    db.commit()

    assert current()["bundle_hash"] == own
    assert current()["base_bundle_hash"] == base


def test_an_unreachable_bucket_during_blob_checks_is_503(
    client: TestClient,
    project: Project,
    editor: dict[str, str],
    bkt: Bucket,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _entry("a", b"payload")

    def down(_digest: str) -> int | None:
        raise BucketUnavailableError

    monkeypatch.setattr(bkt, "head_blob", down)

    res = client.post(_url(project), json=_body(1, [entry]), headers=editor)

    assert res.status_code == 503
    assert "the store is unavailable" in res.json()["detail"]


def _run_auth(db: Session, project: Project) -> tuple[dict[str, str], uuid.UUID]:
    return _token(db, project, published=False)


def _proposal(
    base: int, run_id: uuid.UUID | None, files: list[dict[str, object]], **kw: object
) -> dict:
    body = _body(0, files, run_id=None if run_id is None else str(run_id), **kw)
    del body["version"]
    return {**body, "base_version": base, "cause": "run"}


def _seed(
    client: TestClient, project: Project, auth: dict[str, str], files: list
) -> None:
    res = client.post(_url(project), json=_body(1, files), headers=auth)
    assert res.json()["written"] is True


def _paths(
    client: TestClient, project: Project, auth: dict[str, str]
) -> dict[str, str]:
    cur = client.get(_url(project, "/current"), headers=auth).json()
    return {f["path"]: f["hash"] for f in cur["files"]}


def test_a_proposal_on_current_commits_the_rows_as_sent(
    client: TestClient, bkt: Bucket, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    files = [_entry("a", b"a")]

    res = client.post(_url(project), json=_proposal(0, run_id, files), headers=auth)

    assert res.json() == {
        "version": 1,
        "written": True,
        "merged": False,
        "conflicts": [],
    }
    assert _paths(client, project, auth) == {"a": files[0]["hash"]}
    db.expire_all()
    header = db.scalar(select(StoreSnapshot))
    assert (header.base_version, header.run_id) == (0, run_id)
    doc = json.loads(bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json"))
    assert (doc["base_version"], doc["run_id"]) == (0, str(run_id))
    assert db.get(Run, run_id).published is True


def test_a_changed_path_wins_and_an_untouched_path_takes_current(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    hub_b = _entry("b", b"hub-b")
    client.post(_url(project), json=_body(2, [a, hub_b]), headers=editor)
    new_a = _entry("a", b"run-a")

    res = client.post(
        _url(project), json=_proposal(1, run_id, [new_a, b]), headers=auth
    )

    assert res.json() == {
        "version": 3,
        "written": True,
        "merged": True,
        "conflicts": [],
    }
    assert _paths(client, project, auth) == {"a": new_a["hash"], "b": hub_b["hash"]}
    db.expire_all()
    assert (
        db.scalar(select(StoreSnapshot).where(StoreSnapshot.version == 3)).base_version
        == 1
    )


def test_an_added_path_wins(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    client.post(_url(project), json=_body(2, [a, _entry("h", b"h")]), headers=editor)
    new = _entry("n", b"n")

    client.post(_url(project), json=_proposal(1, run_id, [a, new]), headers=auth)

    assert set(_paths(client, project, auth)) == {"a", "h", "n"}


def test_a_deletion_holds_when_the_hub_left_the_path_and_yields_otherwise(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    hub_b = _entry("b", b"hub-b")
    client.post(_url(project), json=_body(2, [a, hub_b]), headers=editor)

    client.post(_url(project), json=_proposal(1, run_id, []), headers=auth)

    assert _paths(client, project, auth) == {"b": hub_b["hash"]}


def test_a_deletion_of_an_untouched_path_is_dropped(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    hub_c = _entry("c", b"c")
    client.post(_url(project), json=_body(2, [a, b, hub_c]), headers=editor)

    client.post(_url(project), json=_proposal(1, run_id, [a]), headers=auth)

    assert set(_paths(client, project, auth)) == {"a", "c"}


def test_a_replay_answers_not_written(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    body = _proposal(0, run_id, [_entry("a", b"a")])
    client.post(_url(project), json=body, headers=auth)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json() == {
        "version": 1,
        "written": False,
        "merged": False,
        "conflicts": [],
    }


def test_a_noop_proposal_flips_published_without_a_version(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    seeded = db.scalar(select(StoreSnapshot))
    body = _proposal(1, run_id, [a], refs_digest=seeded.refs_digest)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json()["written"] is False
    assert res.json()["version"] == 1
    db.expire_all()
    assert db.get(Run, run_id).published is True
    assert client.get(_url(project, "/2"), headers=auth).status_code == 404


def test_a_proposal_does_not_flag_a_run_of_another_project(
    db: Session, bkt: Bucket, project: Project
) -> None:
    other = Project(name=f"o-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(other)
    db.commit()
    foreign = Run(
        id=uuid.uuid4(), project_id=other.id, workflow="wf", status=RunStatus.RUNNING
    )
    foreign.published = False
    db.add(foreign)
    db.commit()
    body = SnapshotPublish.model_validate(_proposal(0, foreign.id, [_entry("a", b"a")]))

    commit_proposal(db, bkt, project.id, body, caller_run_id=None, acknowledge=True)

    db.expire_all()
    assert db.get(Run, foreign.id).published is False


REFUSED = "the run token's run is neither live nor pending publish"


def test_a_running_run_proposes(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _token(
        db, project, status=RunStatus.RUNNING, published=None, created_at=utcnow()
    )

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 200
    assert res.json()["written"] is True


def test_a_terminal_run_pending_publish_proposes(
    client: TestClient, db: Session, project: Project
) -> None:
    now = utcnow()
    auth, run_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=False,
        created_at=now - timedelta(minutes=5),
        completed_at=now - timedelta(seconds=60),
    )

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 200
    assert res.json()["written"] is True


def test_an_older_pending_run_lands_after_a_newer_one(
    client: TestClient, db: Session, project: Project
) -> None:
    t0 = utcnow() - timedelta(minutes=10)
    done = utcnow() - timedelta(seconds=60)
    old_auth, old_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=False,
        created_at=t0,
        completed_at=done,
    )
    new_auth, new_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=False,
        created_at=t0 + timedelta(minutes=1),
        completed_at=done,
    )
    first = client.post(
        _url(project), json=_proposal(0, new_id, [_entry("n", b"n")]), headers=new_auth
    )
    assert first.json()["version"] == 1

    res = client.post(
        _url(project), json=_proposal(0, old_id, [_entry("o", b"o")]), headers=old_auth
    )

    assert res.status_code == 200
    assert res.json() == {
        "version": 2,
        "written": True,
        "merged": True,
        "conflicts": [],
    }


def test_a_replay_from_a_published_run_answers_not_written(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _token(
        db, project, status=RunStatus.RUNNING, published=False, created_at=utcnow()
    )
    body = _proposal(0, run_id, [_entry("a", b"a")])
    assert client.post(_url(project), json=body, headers=auth).json()["written"]
    run = db.get(Run, run_id)
    db.refresh(run)
    run.status = RunStatus.COMPLETED
    run.completed_at = utcnow()
    db.commit()

    res = client.post(_url(project), json=body, headers=auth)

    assert res.status_code == 200
    assert res.json() == {
        "version": 1,
        "written": False,
        "merged": False,
        "conflicts": [],
    }


def _dir(path: str) -> dict[str, object]:
    return {"path": path, "kind": "dir", "mtime_ns": 5, "mode": 493}


def _link(path: str, target: str) -> dict[str, object]:
    return {"path": path, "kind": "link", "target": target, "mtime_ns": 5}


def _with_entries(body: dict, entries: list[dict[str, object]]) -> dict:
    return {**body, "entries": entries}


def _conflict_setup(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> tuple[dict[str, str], uuid.UUID, dict[str, object], dict[str, object]]:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    return auth, run_id, a, b


def test_both_sides_changing_a_path_lists_it_and_the_proposal_wins(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, _a, b = _conflict_setup(client, db, project, editor)
    client.post(
        _url(project), json=_body(2, [_entry("a", b"hub-a"), b]), headers=editor
    )
    new_a = _entry("a", b"run-a")

    res = client.post(
        _url(project), json=_proposal(1, run_id, [new_a, b]), headers=auth
    )

    assert res.json() == {
        "version": 3,
        "written": True,
        "merged": True,
        "conflicts": ["a"],
    }
    assert _paths(client, project, auth)["a"] == new_a["hash"]
    replay = client.post(
        _url(project), json=_proposal(1, run_id, [new_a, b]), headers=auth
    )
    assert replay.json() == {
        "version": 3,
        "written": False,
        "merged": True,
        "conflicts": ["a"],
    }


def test_a_change_on_another_path_lists_no_conflicts(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, a, b = _conflict_setup(client, db, project, editor)
    client.post(
        _url(project), json=_body(2, [_entry("a", b"hub-a"), b]), headers=editor
    )

    res = client.post(
        _url(project),
        json=_proposal(1, run_id, [a, _entry("b", b"run-b")]),
        headers=auth,
    )

    assert res.json()["conflicts"] == []


def test_both_sides_making_the_identical_change_is_no_conflict(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, _a, b = _conflict_setup(client, db, project, editor)
    same = _entry("a", b"same")
    client.post(_url(project), json=_body(2, [same, b]), headers=editor)
    other = dict(same, mtime_ns=99)

    res = client.post(
        _url(project), json=_proposal(1, run_id, [other, b]), headers=auth
    )

    assert res.json()["conflicts"] == []


def test_a_hub_change_of_only_mtime_is_no_conflict(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, a, b = _conflict_setup(client, db, project, editor)
    client.post(
        _url(project), json=_body(2, [dict(a, mtime_ns=12345), b]), headers=editor
    )

    res = client.post(
        _url(project),
        json=_proposal(1, run_id, [_entry("a", b"run-a"), b]),
        headers=auth,
    )

    assert res.json()["conflicts"] == []


def test_deleting_a_path_the_hub_only_touched_deletes_it_without_conflict(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, a, b = _conflict_setup(client, db, project, editor)
    client.post(
        _url(project), json=_body(2, [dict(a, mtime_ns=12345), b]), headers=editor
    )

    res = client.post(_url(project), json=_proposal(1, run_id, [b]), headers=auth)

    assert res.json()["conflicts"] == []
    assert "a" not in _paths(client, project, auth)


def test_deleting_a_path_the_hub_changed_keeps_the_hub_row_and_lists_it(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, a, _b = _conflict_setup(client, db, project, editor)
    hub_b = _entry("b", b"hub-b")
    client.post(_url(project), json=_body(2, [a, hub_b]), headers=editor)

    res = client.post(_url(project), json=_proposal(1, run_id, [a]), headers=auth)

    assert res.json()["conflicts"] == ["b"]
    assert _paths(client, project, auth)["b"] == hub_b["hash"]


def test_entries_round_trip_through_get_and_the_bucket_index(
    client: TestClient, bkt: Bucket, project: Project, editor: dict[str, str]
) -> None:
    entries = [_link("latest", "d/a"), _dir("empty")]
    body = _with_entries(_body(1, [_entry("d/a", b"a")]), entries)

    res = client.post(_url(project), json=body, headers=editor)

    assert res.status_code == 200
    current = client.get(_url(project, "/current"), headers=editor).json()
    assert [e["path"] for e in current["entries"]] == ["empty", "latest"]
    by_path = {e["path"]: e for e in current["entries"]}
    assert by_path["latest"]["kind"] == "link"
    assert by_path["latest"]["target"] == "d/a"
    assert by_path["empty"]["target"] is None
    doc = json.loads(bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json"))
    assert [e["path"] for e in doc["entries"]] == ["empty", "latest"]
    assert set(doc["entries"][0]) == {"path", "kind", "target", "mtime_ns", "mode"}


def test_a_dir_entry_drops_when_a_file_lands_below_it(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    client.post(
        _url(project), json=_body(2, [a, _entry("out/x", b"x")]), headers=editor
    )
    stale = _with_entries(
        _proposal(1, run_id, [a]), [_dir("out"), _dir("keep"), _dir("new")]
    )

    res = client.post(_url(project), json=stale, headers=auth)

    assert res.status_code == 200
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert [e["path"] for e in current["entries"]] == ["keep", "new"]


def test_a_run_link_over_a_hub_changed_folder_drops_the_rows_beneath_it(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    t = _entry("target/y", b"y")
    _seed(client, project, editor, [_entry("d/x", b"x"), t])
    client.post(
        _url(project), json=_body(2, [_entry("d/x", b"hub-x"), t]), headers=editor
    )
    proposal = _with_entries(_proposal(1, run_id, [t]), [_link("d", "target")])

    res = client.post(_url(project), json=proposal, headers=auth)

    assert res.json()["conflicts"] == ["d", "d/x"]
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert [f["path"] for f in current["files"]] == ["target/y"]
    assert [e["path"] for e in current["entries"]] == ["d"]


def test_a_run_writing_below_a_hub_link_drops_the_link(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    t = _entry("target/y", b"y")
    _seed(client, project, editor, [_entry("d/x", b"x"), t])
    client.post(
        _url(project),
        json=_with_entries(_body(2, [t]), [_link("d", "target")]),
        headers=editor,
    )
    run_x = _entry("d/x", b"run-x")

    res = client.post(
        _url(project), json=_proposal(1, run_id, [run_x, t]), headers=auth
    )

    assert res.json()["conflicts"] == ["d", "d/x"]
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert _paths(client, project, auth)["d/x"] == run_x["hash"]
    assert current["entries"] == []


def test_a_rebuilt_link_with_a_new_mtime_does_not_undo_a_hub_retarget(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a.txt", b"a"), _entry("b.txt", b"b")
    _seed(client, project, editor, [a, b])
    base = _with_entries(_body(2, [a, b]), [_link("latest", "a.txt")])
    client.post(_url(project), json=base, headers=editor)
    hub = _with_entries(_body(3, [a, b]), [_link("latest", "b.txt")])
    client.post(_url(project), json=hub, headers=editor)
    # Restoring v2 gave the link a fresh mtime, and the run changed only `out`.
    rebuilt = {**_link("latest", "a.txt"), "mtime_ns": 999}
    proposal = _with_entries(
        _proposal(2, run_id, [a, b, _entry("out", b"o")]), [rebuilt]
    )

    res = client.post(_url(project), json=proposal, headers=auth)

    assert res.json()["conflicts"] == []
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert current["entries"][0]["target"] == "b.txt"


def test_a_run_folder_below_a_hub_file_drops_the_file(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    client.post(
        _url(project), json=_body(2, [a, _entry("d", b"hub-d")]), headers=editor
    )
    proposal = _with_entries(_proposal(1, run_id, [a]), [_dir("d/x")])

    res = client.post(_url(project), json=proposal, headers=auth)

    assert res.json()["conflicts"] == ["d"]
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert [f["path"] for f in current["files"]] == ["a"]
    assert [e["path"] for e in current["entries"]] == ["d/x"]


def test_a_link_to_a_folder_holding_an_excluded_path_is_published(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    files = [_entry(".snakemake/log/x.log", b"x")]
    body = _with_entries(_body(1, files), [_link("engine", ".snakemake")])

    assert client.post(_url(project), json=body, headers=editor).status_code == 200


def test_a_proposal_adding_only_an_empty_dir_is_written(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])

    res = client.post(
        _url(project),
        json=_with_entries(_proposal(1, run_id, [a]), [_dir("results")]),
        headers=auth,
    )

    assert res.json()["written"] is True
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert [e["path"] for e in current["entries"]] == ["results"]


def test_a_version_without_entries_reads_back_empty(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    client.post(_url(project), json=_body(1, [_entry("a", b"a")]), headers=editor)

    current = client.get(_url(project, "/current"), headers=editor).json()

    assert current["entries"] == []


def _dir_row(path: str) -> SnapshotEntry:
    return SnapshotEntry(path=path, kind="dir", mtime_ns=5, mode=493)


def test_a_merge_of_deep_paths_keeps_the_right_dir_rows() -> None:
    deep = [f"r{i}/" + "/".join("c" * 240) for i in range(2_000)]
    rows: dict[str, snapshots._Row] = {
        path: SnapshotFile(path=path, hash="0" * 64, size=1, mtime_ns=1, mode=420)
        for path in deep
    }
    rows["r0"] = _dir_row("r0")
    rows["empty"] = _dir_row("empty")

    merged, conflicts = snapshots._merge({}, {}, rows)

    assert "r0" not in merged
    assert "empty" in merged
    assert len(merged) == 2_001
    assert conflicts == []


def test_a_sibling_sorting_before_the_children_does_not_hide_them() -> None:
    rows: dict[str, snapshots._Row] = {
        "z": _dir_row("z"),
        "z-a": SnapshotFile(path="z-a", hash="0" * 64, size=1, mtime_ns=1, mode=420),
        "z/x": SnapshotFile(path="z/x", hash="0" * 64, size=1, mtime_ns=1, mode=420),
    }

    merged, _ = snapshots._merge({}, {}, rows)

    assert sorted(merged) == ["z-a", "z/x"]


def test_a_merge_keeps_no_link_whose_target_the_run_removed(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    f = _entry("f", b"f")
    base = _with_entries(_body(1, [f]), [_dir("z")])
    assert client.post(_url(project), json=base, headers=editor).status_code == 200
    hub = _with_entries(_body(2, [f]), [_dir("z"), _link("a", "z")])
    assert client.post(_url(project), json=hub, headers=editor).status_code == 200

    res = client.post(_url(project), json=_proposal(1, run_id, [f]), headers=auth)

    assert res.status_code == 200
    assert res.json()["conflicts"] == ["a"]
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert [e["path"] for e in current["entries"]] == []


def test_a_merge_drops_a_link_left_dangling_by_a_dropped_link(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    f = _entry("f", b"f")
    base = _with_entries(_body(1, [f]), [_dir("z")])
    assert client.post(_url(project), json=base, headers=editor).status_code == 200
    hub = _with_entries(_body(2, [f]), [_dir("z"), _link("a", "z"), _link("b", "a")])
    assert client.post(_url(project), json=hub, headers=editor).status_code == 200

    res = client.post(_url(project), json=_proposal(1, run_id, [f]), headers=auth)

    assert res.json()["conflicts"] == ["a", "b"]
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert current["entries"] == []


def test_a_rebuilt_folder_mtime_on_current_writes_nothing(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    res = client.post(
        _url(project), json=_with_entries(_body(1, [a]), [_dir("d")]), headers=editor
    )
    assert res.json()["written"] is True
    rebuilt = dict(_dir("d"), mtime_ns=99)

    res = client.post(
        _url(project),
        json=_with_entries(_proposal(1, run_id, [a]), [rebuilt]),
        headers=auth,
    )

    assert res.json()["written"] is False


def test_a_file_mtime_change_on_current_is_written(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    assert (
        client.post(_url(project), json=_body(1, [a]), headers=editor).status_code
        == 200
    )
    touched = dict(a, mtime_ns=int(str(a["mtime_ns"])) + 1)

    res = client.post(_url(project), json=_proposal(1, run_id, [touched]), headers=auth)

    assert res.json()["written"] is True


def _noop_conflict_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> tuple[dict[str, str], uuid.UUID, dict]:
    auth, run_id, a, _b = _conflict_setup(client, db, project, editor)
    client.post(
        _url(project), json=_body(2, [a, _entry("b", b"hub-b")]), headers=editor
    )
    body = _proposal(1, run_id, [a])
    res = client.post(_url(project), json=body, headers=auth)
    assert res.json()["conflicts"] == ["b"]
    assert res.json()["written"] is False
    return auth, run_id, body


def test_a_no_op_merge_keeps_its_conflict_on_the_run(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    _auth, run_id, _ = _noop_conflict_proposal(client, db, project, editor)

    db.expire_all()
    assert db.get(Run, run_id).publish_conflicts == ["b"]
    assert (
        db.scalar(select(StoreSnapshot).where(StoreSnapshot.run_id == run_id)) is None
    )


def test_a_replayed_no_op_proposal_returns_the_same_conflicts(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, _, body = _noop_conflict_proposal(client, db, project, editor)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.status_code == 200
    assert res.json()["written"] is False
    assert res.json()["version"] == 2
    assert res.json()["conflicts"] == ["b"]


def test_a_written_merge_stores_its_conflicts_on_the_run(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, a, _b = _conflict_setup(client, db, project, editor)
    client.post(
        _url(project), json=_body(2, [a, _entry("b", b"hub-b")]), headers=editor
    )
    res = client.post(
        _url(project),
        json=_proposal(1, run_id, [a, _entry("b", b"run-b")]),
        headers=auth,
    )

    assert res.json()["written"] is True
    assert res.json()["conflicts"] == ["b"]
    db.expire_all()
    assert db.get(Run, run_id).publish_conflicts == ["b"]


def test_repro_merged_proposal_exceeds_the_file_cap(
    db: Session, bkt: Bucket, project: Project, cap_files: Callable[[int], None]
) -> None:
    cap_files(2)

    def run_id() -> uuid.UUID:
        return _token(
            db, project, status=RunStatus.RUNNING, published=None, created_at=utcnow()
        )[1]

    first = SnapshotPublish.model_validate(
        _proposal(0, run_id(), [_entry("a", b"a"), _entry("b", b"b")])
    )
    commit_proposal(db, bkt, project.id, first, caller_run_id=None, acknowledge=False)
    second = SnapshotPublish.model_validate(
        _proposal(0, run_id(), [_entry("c", b"c"), _entry("d", b"d")])
    )

    with pytest.raises(Exception, match="at most"):
        commit_proposal(
            db, bkt, project.id, second, caller_run_id=None, acknowledge=False
        )


def test_repro_a_replay_of_a_committed_oversized_snapshot_is_acknowledged(
    client: TestClient,
    project: Project,
    editor: dict[str, str],
    cap_files: Callable[[int], None],
) -> None:
    files = [_entry(f"f{i}.txt", b"same") for i in range(3)]
    first = client.post(_url(project), json=_body(1, files), headers=editor)
    assert first.status_code == 200
    # A snapshot committed before the cap existed, then the same body replayed.
    cap_files(2)

    replay = client.post(_url(project), json=_body(1, files), headers=editor)

    assert replay.status_code == 200, replay.text
    assert replay.json()["written"] is False


def test_a_proposal_replay_by_run_id_is_acknowledged_after_the_cap_drops(
    client: TestClient,
    db: Session,
    project: Project,
    cap_files: Callable[[int], None],
) -> None:
    auth, run_id = _run_auth(db, project)
    body = _proposal(0, run_id, [_entry(f"f{i}", b"x") for i in range(3)])
    assert client.post(_url(project), json=body, headers=auth).json()["written"]
    cap_files(2)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.status_code == 200, res.text
    assert res.json()["written"] is False


def test_a_session_presign_records_nothing(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    digest = hashlib.sha256(b"x").hexdigest()

    client.post(
        "/store/uploads",
        json={"hash": digest, "size": 1, "project_id": str(project.id)},
    )

    assert pending(db) == set()


def test_a_proposal_commit_clears_the_pending_rows_of_its_blobs(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    entry = _entry("a", b"a")
    other = hashlib.sha256(b"other").hexdigest()
    db.add_all(
        [
            StorePendingUpload(digest=str(entry["hash"]), run_id=run_id),
            StorePendingUpload(digest=other, run_id=run_id),
        ]
    )
    db.commit()

    client.post(_url(project), json=_proposal(0, run_id, [entry]), headers=auth)

    assert {digest for digest, _ in pending(db)} == {other}


def test_a_replayed_merged_no_op_still_answers_merged(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, body = _noop_conflict_proposal(client, db, project, editor)
    db.expire_all()
    run = db.get(Run, run_id)
    run.status = RunStatus.COMPLETED
    run.completed_at = utcnow()
    db.commit()

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json()["conflicts"] == ["b"]
    assert res.json()["merged"] is True


def _current_rows(
    client: TestClient, project: Project, auth: dict[str, str]
) -> dict[str, dict]:
    current = client.get(_url(project, "/current"), headers=auth).json()
    return {r["path"]: r for r in current["files"] + current["entries"]}


def test_a_held_path_keeps_the_hubs_row_on_a_same_version_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    res = client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_link("latest", "a")]),
        headers=editor,
    )
    assert res.json()["written"] is True
    local = _entry("latest/untracked.txt", b"u")

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, local]), "held": ["latest"]},
        headers=auth,
    )

    assert res.json()["written"] is False
    rows = _current_rows(client, project, auth)
    assert set(rows) == {"a", "latest"}
    assert rows["latest"]["target"] == "a"


def test_a_held_path_survives_a_stale_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_link("latest", "a")]),
        headers=editor,
    )
    client.post(
        _url(project),
        json=_with_entries(_body(2, [a, b]), [_link("latest", "a")]),
        headers=editor,
    )

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, _entry("c", b"c")]), "held": ["latest"]},
        headers=auth,
    )

    assert res.json()["written"] is True
    assert set(_current_rows(client, project, auth)) == {"a", "b", "c", "latest"}


def test_a_held_path_keeps_the_hubs_concurrent_change(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    client.post(
        _url(project),
        json=_with_entries(_body(1, [a, b]), [_link("latest", "a")]),
        headers=editor,
    )
    client.post(
        _url(project),
        json=_with_entries(_body(2, [a, b]), [_link("latest", "b")]),
        headers=editor,
    )

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, b, _entry("c", b"c")]), "held": ["latest"]},
        headers=auth,
    )

    assert res.json()["conflicts"] == []
    assert _current_rows(client, project, auth)["latest"]["target"] == "b"


def test_repro_a_link_beneath_an_ancestor_link_to_a_missing_path_is_dropped() -> None:
    f = SnapshotFile(path="d/f", hash="0" * 64, size=1, mtime_ns=1, mode=420)
    merged: dict[str, snapshots._Row] = {
        "d/f": f,
        "x": SnapshotEntry(path="x", kind="link", target="d", mtime_ns=5),
        "y": SnapshotEntry(path="y", kind="link", target="x/missing", mtime_ns=5),
        "z": SnapshotEntry(path="z", kind="link", target="x/f", mtime_ns=5),
    }
    conflicts: set[str] = set()

    snapshots._drop_dangling(merged, conflicts)

    assert "z" in merged
    assert "y" not in merged, sorted(merged)
    assert conflicts == {"y"}


def test_repro_held_descendant_beneath_a_proposed_file(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    res = client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_dir("d/empty")]),
        headers=editor,
    )
    assert res.json()["written"] is True

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, _entry("d", b"d")]), "held": ["d/empty"]},
        headers=auth,
    )

    rows = _current_rows(client, project, auth)
    assert not ({"d", "d/empty"} <= set(rows)), (res.status_code, sorted(rows))


def test_a_held_subtree_wins_over_a_proposed_file_above_it_on_a_stale_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_dir("d/empty")]),
        headers=editor,
    )
    client.post(
        _url(project),
        json=_with_entries(_body(2, [a, b]), [_dir("d/empty")]),
        headers=editor,
    )

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, _entry("d", b"d")]), "held": ["d/empty"]},
        headers=auth,
    )

    assert res.status_code == 200
    assert set(_current_rows(client, project, auth)) == {"a", "b", "d/empty"}


def test_a_viewer_reads_a_version(
    client: TestClient,
    app: FastAPI,
    db: Session,
    project: Project,
    editor: dict[str, str],
) -> None:
    client.post(_url(project), json=_body(1, [_entry("a", b"a")]), headers=editor)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    assert client.get(_url(project, "/1")).status_code == 200


class Env:
    """One project, an editor session, and the requests the error tables send."""

    def __init__(
        self,
        client: TestClient,
        app: FastAPI,
        db: Session,
        project: Project,
        editor: dict[str, str],
        cap_files: Callable[[int], None],
    ) -> None:
        self.client, self.app, self.db, self.project = client, app, db, project
        self.editor, self.set_cap = editor, cap_files
        self.version = 0
        self.runs: dict[uuid.UUID, bool | None] = {}

    def cap(self, limit: int) -> "Env":
        self.set_cap(limit)
        return self

    def post(self, body: dict, auth: dict[str, str] | None = None) -> Response:
        headers = self.editor if auth is None else auth
        res = self.client.post(_url(self.project), json=body, headers=headers)
        if res.status_code == 200:
            self.version = max(self.version, res.json()["version"])
        return res

    def get(self, tail: str) -> Response:
        return self.client.get(_url(self.project, tail), headers=self.editor)

    def seed(self, files: list[dict[str, object]]) -> "Env":
        assert self.post(_body(1, files)).json()["written"] is True
        return self

    def run(self, **kw: object) -> tuple[dict[str, str], uuid.UUID]:
        kw.setdefault("published", False)
        auth, run_id = _token(self.db, self.project, **kw)
        self.runs[run_id] = kw["published"]
        return auth, run_id

    def propose(
        self, base: int, files: list[dict[str, object]], **kw: object
    ) -> Response:
        auth, run_id = self.run()
        return self.post(_proposal(base, run_id, files, **kw), auth)

    def assert_unwritten(self) -> None:
        self.db.expire_all()
        project = self.db.get(Project, self.project.id)
        assert (project.snapshot_version or 0) == self.version
        for run_id, published in self.runs.items():
            assert self.db.get(Run, run_id).published is published


@pytest.fixture
def env(
    client: TestClient,
    app: FastAPI,
    db: Session,
    project: Project,
    editor: dict[str, str],
    cap_files: Callable[[int], None],
) -> Env:
    return Env(client, app, db, project, editor, cap_files)


def _grace(status: RunStatus, *, published: bool | None) -> dict[str, object]:
    now = utcnow()
    return {
        "status": status,
        "published": published,
        "created_at": now - timedelta(minutes=5),
        "completed_at": now - timedelta(seconds=60),
    }


GHOST_ROW = {"path": "g", "hash": GHOST, "size": 3, "mtime_ns": 1, "mode": 420}
SAFE = "safe/a"


def _merged_over_the_cap(e: Env) -> Response:
    a = _entry("a", b"a")
    e.cap(2).seed([a])
    e.post(_body(2, [a, _entry("h", b"h")]))
    return e.propose(1, [a, _entry("n", b"n")])


def _held_row_the_merge_drops(e: Env) -> Response:
    a, h = _entry("a", b"a"), _entry("h", b"gone")
    e.post(_body(1, [a, h]))
    e.post(_body(2, [a]))
    boto3.client("s3", region_name="us-east-1").delete_object(
        Bucket=NAME, Key=f"objects/{h['hash']}"
    )
    return e.propose(1, [a, {**h, "path": "n"}], held=["h"])


def _row_beneath_a_link_on_a_proposal(e: Env) -> Response:
    a = _entry(SAFE, b"a")
    e.seed([a])
    auth, run_id = e.run()
    body = _with_entries(
        _proposal(1, run_id, [a, _entry("x/f", b"f")]), [_link("x", "safe")]
    )
    return e.post(body, auth)


def _publish_with_entries(
    files: list[tuple[str, bytes]], entries: list[dict[str, object]]
) -> Callable[[Env], Response]:
    return lambda e: e.post(
        _with_entries(_body(1, [_entry(p, d) for p, d in files]), entries)
    )


def _version_read(version: str) -> Callable[[Env], Response]:
    return lambda e: e.get(f"/{version}")


def _publish_path(path: str) -> Callable[[Env], Response]:
    return lambda e: e.post(_body(1, [_entry(path, b"a")]))


def _oversized(field: str) -> Callable[[Env], Response]:
    def send(e: Env) -> Response:
        body = _body(1, [])
        del body["version"]
        return e.post({**body, field: 2**70})

    return send


_BAD_LINK_TARGETS = [
    ("/etc/hosts", "invalid link target"),
    ("../x", "outside the project or excluded"),
    ("../../x", "outside the project or excluded"),
    (".git", "outside the project or excluded"),
    (".", "outside the project or excluded"),
    ("a\\b", "invalid link target"),
    ("x/..", "invalid link target"),
    ("x/../a", "invalid link target"),
    ("a/./../a", "invalid link target"),
    (".snakemake/conda", "outside the project or excluded"),
    ("sub/.git/config", "outside the project or excluded"),
]
_BAD_ENTRIES = [
    ("link-without-target", {"path": "l", "kind": "link"}, "a link needs a target"),
    (
        "dir-with-target",
        {"path": "d", "kind": "dir", "target": "a"},
        "a link needs a target and a dir has none",
    ),
    ("dir-over-a-file", _dir("a"), "duplicate paths"),
    ("dir-in-git", _dir(".git/x"), "excluded snapshot path"),
    ("dir-absolute", _dir("/abs"), "invalid snapshot path"),
    ("link-named-pypsa-app", _link(".pypsa-app", "a"), "excluded snapshot path"),
    ("dir-nested-git", _dir("sub/.git"), "excluded snapshot path"),
]


@pytest.mark.parametrize(
    ("send", "detail"),
    [
        pytest.param(
            lambda e: e.post(_body(1, [GHOST_ROW])),
            "the store lacks these blobs",
            id="publish-missing-blob",
        ),
        pytest.param(
            lambda e: e.post(_body(1, [_entry("a", b"payload")], bundle_hash=GHOST)),
            GHOST,
            id="publish-missing-bundle",
        ),
        pytest.param(
            lambda e: e.post({**_body(1, []), "base_version": 0}),
            "exactly one of version and base_version",
            id="publish-both-versions",
        ),
        pytest.param(
            lambda e: e.cap(2).post(
                _body(1, [_entry(f"f{i}.txt", b"same") for i in range(3)])
            ),
            "at most 2 files",
            id="publish-more-rows-than-the-cap",
        ),
        pytest.param(
            lambda e: e.cap(2).post(
                _with_entries(
                    _body(1, [_entry("f.txt", b"same")]), [_dir("d1"), _dir("d2")]
                )
            ),
            "at most 2 files",
            id="publish-more-entries-than-the-cap",
        ),
        *[
            pytest.param(
                _publish_path(p), f"snapshot path {p!r}", id=f"publish-path-{p}"
            )
            for p in [
                "/abs",
                "../up",
                "a/../b",
                ".git/config",
                ".pixi/x",
                ".snakemake/conda/e",
            ]
        ],
        pytest.param(
            lambda e: e.propose(0, [GHOST_ROW]),
            "the store lacks these blobs",
            id="proposal-missing-blob",
        ),
        pytest.param(
            lambda e: e.propose(4, []),
            "base_version is ahead",
            id="proposal-base-ahead",
        ),
        pytest.param(
            lambda e: e.propose(0, [], held=["../x"]),
            "snapshot path '../x'",
            id="proposal-bad-held-path",
        ),
        *[
            pytest.param(
                lambda e, p=p: e.propose(0, [_entry(p, b"a")]),
                f"excluded snapshot path {p!r}",
                id=f"proposal-path-{p}",
            )
            for p in ["sub/.git/config", ".GIT/hooks/post-checkout"]
        ],
        pytest.param(
            _merged_over_the_cap, "at most 2 files", id="proposal-merged-over-the-cap"
        ),
        pytest.param(
            _held_row_the_merge_drops,
            "the store lacks these blobs",
            id="proposal-held-row-the-merge-drops",
        ),
        *[
            pytest.param(_version_read(v), fragment, id=f"read-version-{v}")
            for v, fragment in [
                ("99999999999999999999", "less than or equal to 2147483647"),
                (str(2**31), "less than or equal to 2147483647"),
                ("-1", "greater than or equal to 1"),
                ("0", "greater than or equal to 1"),
            ]
        ],
        pytest.param(
            _oversized("version"),
            "less than or equal to 2147483647",
            id="publish-oversized-version",
        ),
        pytest.param(
            _oversized("base_version"),
            "less than or equal to 2147483647",
            id="publish-oversized-base-version",
        ),
        pytest.param(
            lambda e: e.client.post(
                "/store/uploads", json={"hash": GHOST, "size": 1}, headers=e.editor
            ),
            "names its project_id",
            id="upload-without-a-project",
        ),
        *[
            pytest.param(
                _publish_with_entries([("a", b"a")], [_link("l", t)]),
                fragment,
                id=f"link-target-{t}",
            )
            for t, fragment in _BAD_LINK_TARGETS
        ],
        pytest.param(
            _publish_with_entries([("a", b"a")], [_link("d/l", "../../a")]),
            "outside the project or excluded",
            id="link-escaping-below-a-folder",
        ),
        pytest.param(
            _publish_with_entries([("d/a", b"a")], [_link("d/l", "")]),
            "outside the project or excluded",
            id="link-empty-target",
        ),
        *[
            pytest.param(_publish_with_entries([("a", b"a")], [bad]), fragment, id=name)
            for name, bad, fragment in _BAD_ENTRIES
        ],
        pytest.param(
            _publish_with_entries([(SAFE, b"a")], [_link("x", "safe"), _dir("x/y")]),
            "lies beneath a file or link",
            id="row-beneath-a-link-in-entries",
        ),
        pytest.param(
            _publish_with_entries([(SAFE, b"a"), ("x/f", b"f")], [_link("x", "safe")]),
            "lies beneath a file or link",
            id="file-beneath-a-link",
        ),
        pytest.param(
            _publish_with_entries([(SAFE, b"a"), ("x", b"x")], [_dir("x/y")]),
            "lies beneath a file or link",
            id="dir-beneath-a-file",
        ),
        pytest.param(
            _row_beneath_a_link_on_a_proposal,
            "lies beneath a file or link",
            id="proposal-row-beneath-a-link",
        ),
    ],
)
def test_a_refused_snapshot_request_is_422(
    env: Env, send: Callable[[Env], Response], detail: str
) -> None:
    res = send(env)

    assert res.status_code == 422
    assert detail in res.text
    env.assert_unwritten()


def _other_project_token(e: Env) -> Response:
    other = Project(name="other", workflow_sha="sha1")
    e.db.add(other)
    e.db.commit()
    return e.post(_body(1, [_entry("a", b"a")]), _token(e.db, other)[0])


def _viewer_publishes(e: Env) -> Response:
    e.seed([_entry("a", b"a")])
    viewer = add_user(e.db)
    add_member(e.db, e.project, viewer, ProjectRole.VIEWER)
    authenticate_as(e.app, viewer)
    return e.client.post(_url(e.project), json=_body(2, [_entry("b", b"b")]))


def _session_names_a_run(*, proposal: bool) -> Callable[[Env], Response]:
    def send(e: Env) -> Response:
        run_id = e.run()[1]
        files = [_entry("a", b"a")]
        if proposal:
            return e.post(_proposal(0, run_id, files))
        return e.post(_body(1, files, run_id=str(run_id)))

    return send


def _session_claims_the_template_cause(*, proposal: bool) -> Callable[[Env], Response]:
    body = _proposal(0, None, []) if proposal else _body(1, [])
    return lambda e: e.post({**body, "cause": "template"})


def _token_direct_publish(run: Callable[[], dict]) -> Callable[[Env], Response]:
    return lambda e: e.post(
        _body(1, [_entry("a", b"a")], cause="upload"), e.run(**run())[0]
    )


def _token_proposal(run: Callable[[], dict]) -> Callable[[Env], Response]:
    def send(e: Env) -> Response:
        auth, run_id = e.run(**run())
        return e.post(_proposal(0, run_id, [_entry("a", b"a")]), auth)

    return send


@pytest.mark.parametrize(
    ("send", "detail"),
    [
        pytest.param(
            _other_project_token, "belongs to another project", id="token-other-project"
        ),
        pytest.param(
            lambda e: e.post(_proposal(0, uuid.uuid4(), []), e.run()[0]),
            "belongs to another run",
            id="token-proposal-names-another-run",
        ),
        pytest.param(
            _token_direct_publish(lambda: {"published": None}),
            "a run token publishes only by proposal",
            id="token-direct-publish-while-running",
        ),
        pytest.param(
            _token_direct_publish(lambda: _grace(RunStatus.COMPLETED, published=True)),
            "a run token publishes only by proposal",
            id="token-direct-publish-in-grace",
        ),
        pytest.param(
            _token_proposal(lambda: _grace(RunStatus.COMPLETED, published=True)),
            REFUSED,
            id="token-proposal-of-a-published-run",
        ),
        pytest.param(
            _token_proposal(lambda: _grace(RunStatus.FAILED, published=None)),
            REFUSED,
            id="token-proposal-with-nothing-to-publish",
        ),
        pytest.param(
            _viewer_publishes, "You need the editor role", id="viewer-publish"
        ),
        pytest.param(
            _session_names_a_run(proposal=False),
            "only a run token names a run",
            id="session-publish-names-a-run",
        ),
        pytest.param(
            _session_names_a_run(proposal=True),
            "only a run token names a run",
            id="session-proposal-names-a-run",
        ),
        pytest.param(
            _session_claims_the_template_cause(proposal=False),
            "only the hub publishes a snapshot with cause template",
            id="session-publish-claims-the-template-cause",
        ),
        pytest.param(
            _session_claims_the_template_cause(proposal=True),
            "only the hub publishes a snapshot with cause template",
            id="session-proposal-claims-the-template-cause",
        ),
    ],
)
def test_a_refused_caller_is_403(
    env: Env, send: Callable[[Env], Response], detail: str
) -> None:
    res = send(env)

    assert res.status_code == 403
    assert detail in res.json()["detail"]
    env.assert_unwritten()


@pytest.mark.parametrize(
    "send",
    [
        pytest.param(
            lambda e: e.seed([_entry("a", b"a")]).post(_body(1, [_entry("b", b"b")])),
            id="second-writer-of-one-version",
        ),
        pytest.param(
            lambda e: e.post(_body(3, [_entry("b", b"b")])),
            id="version-ahead-of-current",
        ),
    ],
)
def test_a_publish_at_the_wrong_version_is_409(
    env: Env, send: Callable[[Env], Response]
) -> None:
    res = send(env)

    assert res.status_code == 409
    assert res.json()["code"] == "snapshot_conflict"
    assert "the version holds a different snapshot" in res.json()["detail"]
    env.assert_unwritten()


SHA1 = "1" * 40
SHA256 = "2" * 64


@pytest.mark.parametrize("sha", [SHA1, SHA256])
def test_the_git_fields_round_trip_through_get_and_the_bucket_index(
    client: TestClient,
    bkt: Bucket,
    project: Project,
    editor: dict[str, str],
    sha: str,
) -> None:
    files = [dict(_entry("a", b"a"), tracked=True), _entry("b", b"b")]
    links = {"data/latest": "../a"}
    body = _body(1, files, git_sha=sha, tracked_links=links)

    assert client.post(_url(project), json=body, headers=editor).status_code == 200

    current = client.get(_url(project, "/current"), headers=editor).json()
    doc = json.loads(bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json"))
    for got in (current, doc):
        assert got["git_sha"] == sha
        assert got["tracked_links"] == links
        assert [(f["path"], f["tracked"]) for f in got["files"]] == [
            ("a", True),
            ("b", False),
        ]


def test_a_proposal_differing_only_in_the_commit_writes_a_version(
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
) -> None:
    files = [_entry("a", b"a")]
    body = _body(1, files, git_sha=SHA1)
    client.post(_url(project), json=body, headers=editor)
    proposal = {**body, "base_version": 1, "git_sha": SHA256}
    del proposal["version"]

    res = client.post(_url(project), json=proposal, headers=editor)

    assert res.json()["written"] is True
    current = client.get(_url(project, "/current"), headers=editor).json()
    assert current["git_sha"] == SHA256


def test_marking_a_file_tracked_alone_writes_nothing(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    a = _entry("a", b"a")
    client.post(_url(project), json=_body(1, [a]), headers=editor)

    res = client.post(
        _url(project), json=_body(2, [dict(a, tracked=True)]), headers=editor
    )

    assert res.json() == {
        "version": 1,
        "written": False,
        "merged": False,
        "conflicts": [],
    }


def test_a_proposal_correcting_only_a_tracked_flag_writes_a_version(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    a = _entry("a", b"a")
    client.post(_url(project), json=_body(1, [a]), headers=editor)

    res = client.post(
        _url(project), json=_proposal(1, None, [dict(a, tracked=True)]), headers=editor
    )

    assert res.json()["written"] is True
    assert _current(client, project, editor)["files"][0]["tracked"] is True


@pytest.mark.parametrize(
    "git",
    [
        {"tracked_links": {"l": "/etc/hosts"}},
        {"tracked_links": {"l": "../x"}},
        {"tracked_links": {"d/l": "../../x"}},
        {"tracked_links": {"l": ""}},
        {"tracked_links": {"l": "a/../x"}},
        {"tracked_links": {"../l": "a"}},
        {"tracked_links": {".git/l": "a"}},
        {"tracked_links": {"l": ".git"}},
        {"tracked_links": {"d/l": "../.git/hooks"}},
        {"tracked_links": {"l": "d", "l/m": "a"}},
        {"git_sha": "1" * 39},
        {"git_sha": "1" * 41},
        {"git_sha": "A" * 40},
    ],
)
@pytest.mark.parametrize("target", [{"version": 1}, {"base_version": 0}])
def test_unsafe_git_fields_are_refused(
    client: TestClient,
    project: Project,
    editor: dict[str, str],
    git: dict[str, object],
    target: dict[str, int],
) -> None:
    body = {**_body(1, [_entry("a", b"a")]), **git}
    del body["version"]

    res = client.post(_url(project), json={**body, **target}, headers=editor)

    assert res.status_code == 422
    assert client.get(_url(project, "/current"), headers=editor).status_code == 404


def test_the_hub_store_keeps_the_git_fields(
    bkt: Bucket, db: Session, project: Project
) -> None:
    digest, size = _put_blob(b"a")
    store = HubStore(lambda: nullcontext(db), bkt, project.id)
    header = Header(
        version=None,
        base_version=0,
        git_sha=SHA1,
        tracked_links={"l": "a"},
    )

    store.publish(header, [FileRow("a", digest, size, 5, 0o644, tracked=True)], [])
    snap = store.snapshot(None)

    assert snap is not None
    got = snap.header
    assert (got.git_sha, got.tracked_links) == (SHA1, {"l": "a"})
    assert [(f.path, f.tracked) for f in snap.files] == [("a", True)]


_HUB_GIT = {
    "refs_digest": "a" * 64,
    "origin_url": "https://example.invalid/x",
    "pinned_ref": "main",
    "git_sha": SHA1,
    "tracked_links": {"latest": "a"},
}


def _current(
    client: TestClient, project: Project, auth: dict[str, str]
) -> dict[str, object]:
    return client.get(_url(project, "/current"), headers=auth).json()


def _git_of(doc: dict[str, object]) -> dict[str, object]:
    return {k: doc[k] for k in ("bundle_hash", *_HUB_GIT)}


@pytest.mark.parametrize("base", [1, 2], ids=["stale-base", "current-base"])
def test_a_run_proposal_merges_files_and_keeps_the_hubs_git_state(
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
    base: int,
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    bundle, _ = _put_blob(b"bundle")
    hub = {**_HUB_GIT, "bundle_hash": bundle}
    client.post(_url(project), json=_body(1, [a], **hub), headers=editor)
    client.post(
        _url(project),
        json=_body(2, [a, _entry("h", b"h")], **hub),
        headers=editor,
    )
    new = _entry("n", b"n")
    files = [a, new] if base == 1 else [a, _entry("h", b"h"), new]

    res = client.post(
        _url(project),
        json=_proposal(
            base,
            run_id,
            files,
            bundle_hash="f" * 64,
            refs_digest="b" * 64,
            origin_url="https://run.invalid/y",
            pinned_ref="run",
            git_sha=SHA256,
            tracked_links={"evil": "/etc/hosts"},
        ),
        headers=auth,
    )

    assert res.json()["written"] is True
    current = _current(client, project, editor)
    assert _git_of(current) == hub
    assert {f["path"] for f in current["files"]} == {"a", "h", "n"}


def test_a_first_run_proposal_records_no_git_state(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    files = [dict(_entry("a", b"a"), tracked=True)]

    client.post(
        _url(project),
        json=_proposal(0, run_id, files, git_sha=SHA1),
        headers=auth,
    )

    current = _current(client, project, auth)
    assert _git_of(current) == {
        "bundle_hash": None,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "git_sha": None,
        "tracked_links": {},
    }
    assert [f["tracked"] for f in current["files"]] == [False]


@pytest.mark.parametrize("base", [1, 2], ids=["stale-base", "current-base"])
def test_a_run_proposal_keeps_edited_files_tracked_and_new_ones_untracked(
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
    base: int,
) -> None:
    auth, run_id = _run_auth(db, project)
    a = dict(_entry("a", b"a"), tracked=True)
    client.post(_url(project), json=_body(1, [a]), headers=editor)
    client.post(_url(project), json=_body(2, [a, _entry("h", b"h")]), headers=editor)
    edited = _entry("a", b"run-a")
    new = dict(_entry("n", b"n"), tracked=True)

    client.post(
        _url(project), json=_proposal(base, run_id, [edited, new]), headers=auth
    )

    tracked = {
        f["path"]: f["tracked"] for f in _current(client, project, editor)["files"]
    }
    assert (tracked["a"], tracked["n"]) == (True, False)


def test_a_stale_session_proposal_with_new_refs_moves_the_git_state(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    a = dict(_entry("a", b"a"), tracked=True)
    kept = dict(_entry("k", b"k"), tracked=True)
    client.post(_url(project), json=_body(1, [a, kept], **_HUB_GIT), headers=editor)
    client.post(
        _url(project),
        json=_body(2, [a, kept, _entry("h", b"h")], **_HUB_GIT),
        headers=editor,
    )
    moved = {**_HUB_GIT, "refs_digest": "b" * 64, "git_sha": SHA256}
    n = dict(_entry("n", b"n"), tracked=True)
    proposal = _proposal(1, None, [dict(a, tracked=False), n], **moved)

    res = client.post(_url(project), json={**proposal, "held": ["k"]}, headers=editor)

    assert res.json()["written"] is True
    current = _current(client, project, editor)
    assert _git_of(current) == {**moved, "bundle_hash": None}
    assert {f["path"]: f["tracked"] for f in current["files"]} == {
        "a": False,
        "h": False,
        "k": True,
        "n": True,
    }
