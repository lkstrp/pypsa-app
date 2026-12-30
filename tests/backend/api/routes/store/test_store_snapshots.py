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

from pypsa_app.backend.bucket import require_bucket
from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Run,
    RunDelivery,
    RunStatus,
    StorePendingUpload,
    StoreSnapshot,
    WorkflowTemplate,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.store import (
    SnapshotPublish,
)
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store import snapshots
from pypsa_app.backend.services.store.snapshots import commit_proposal
from runner.plugin.pypsa_app_snapshot import FileRow, Header
from tests.backend.api.routes.store.helpers import NAME
from tests.support.bucket import put_chunked
from tests.support.hubstore import pending
from tests.support.settings import settings_override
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
    delivery: RunDelivery = RunDelivery.NONE,
    created_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> tuple[dict[str, str], uuid.UUID]:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=status,
        delivery=delivery,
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
    assert current["entries"] == []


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


def test_the_blobs_and_the_bundle_of_a_snapshot_are_downloadable_through_objects(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    bundle, _size = _put_blob(b"git bundle bytes")
    posted = client.post(
        _url(project), json=_body(1, [entry], bundle_hash=bundle), headers=editor
    )
    assert posted.status_code == 200

    for digest in (entry["hash"], bundle):
        assert client.get(f"/store/objects/{digest}").status_code == 307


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
    return _token(db, project, delivery=RunDelivery.PENDING)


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


def _hub_publishes(db: Session, project: Project, body: dict) -> None:
    """Publish as the hub does while a run is live, past the session's refusal."""
    snapshots.publish_snapshot(
        db, require_bucket(), project.id, SnapshotPublish.model_validate(body)
    )


def _paths(
    client: TestClient, project: Project, auth: dict[str, str]
) -> dict[str, str]:
    cur = client.get(_url(project, "/current"), headers=auth).json()
    return {f["path"]: f["hash"] for f in cur["files"]}


def test_a_running_runs_proposal_on_current_commits_the_rows_as_sent(
    client: TestClient, bkt: Bucket, db: Session, project: Project
) -> None:
    auth, run_id = _token(
        db, project, status=RunStatus.RUNNING, delivery=RunDelivery.NONE
    )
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
    assert db.get(Run, run_id).delivery == RunDelivery.DONE


def test_a_noop_proposal_flips_published_without_a_version(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    auth, run_id = _run_auth(db, project)
    seeded = db.scalar(select(StoreSnapshot))
    body = _proposal(1, run_id, [a], refs_digest=seeded.refs_digest)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json()["written"] is False
    assert res.json()["version"] == 1
    db.expire_all()
    assert db.get(Run, run_id).delivery == RunDelivery.DONE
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
    foreign.delivery = RunDelivery.PENDING
    db.add(foreign)
    db.commit()
    body = SnapshotPublish.model_validate(_proposal(0, foreign.id, [_entry("a", b"a")]))

    commit_proposal(db, bkt, project.id, body, caller_run_id=None, acknowledge=True)

    db.expire_all()
    assert db.get(Run, foreign.id).delivery == RunDelivery.PENDING


REFUSED = "the run token's run is neither live nor pending publish"


def test_an_older_pending_run_lands_after_a_newer_one(
    client: TestClient, db: Session, project: Project
) -> None:
    t0 = utcnow() - timedelta(minutes=10)
    done = utcnow() - timedelta(seconds=60)
    old_auth, old_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        delivery=RunDelivery.PENDING,
        created_at=t0,
        completed_at=done,
    )
    new_auth, new_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        delivery=RunDelivery.PENDING,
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
        db,
        project,
        status=RunStatus.RUNNING,
        delivery=RunDelivery.PENDING,
        created_at=utcnow(),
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


@pytest.mark.parametrize("proposal", [False, True], ids=["direct", "proposal"])
def test_a_session_publish_is_refused_while_a_run_is_live(
    *,
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
    proposal: bool,
) -> None:
    first = _body(1, [_entry("a", b"a")])
    client.post(_url(project), json=first, headers=editor)
    _, run_id = _token(db, project, status=RunStatus.QUEUED)
    files = [_entry("b", b"b")]
    body = _proposal(1, None, files) if proposal else _body(2, files)

    res = client.post(_url(project), json=body, headers=editor)
    replay = client.post(_url(project), json=first, headers=editor)

    for refused in (res, replay):
        assert refused.status_code == 409
        assert refused.json()["code"] == "run_in_progress"
        assert refused.json()["run_id"] == str(run_id)
    assert client.get(_url(project, "/2"), headers=editor).status_code == 404


def test_an_ended_runs_proposal_lands_while_a_newer_run_is_live(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        delivery=RunDelivery.PENDING,
        completed_at=utcnow(),
    )
    _token(db, project)

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 200
    assert res.json()["written"] is True


def _dir(path: str) -> dict[str, object]:
    return {"path": path, "kind": "dir", "mtime_ns": 5, "mode": 493}


def _link(path: str, target: str) -> dict[str, object]:
    return {"path": path, "kind": "link", "target": target, "mtime_ns": 5}


def _with_entries(body: dict, entries: list[dict[str, object]]) -> dict:
    return {**body, "entries": entries}


def _conflict_setup(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> tuple[dict[str, str], uuid.UUID, dict[str, object], dict[str, object]]:
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    auth, run_id = _run_auth(db, project)
    return auth, run_id, a, b


def test_both_sides_changing_a_path_lists_it_and_the_proposal_wins(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id, _a, b = _conflict_setup(client, db, project, editor)
    _hub_publishes(db, project, _body(2, [_entry("a", b"hub-a"), b]))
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
    assert _paths(client, project, auth) == {"a": new_a["hash"], "b": b["hash"]}
    db.expire_all()
    merged = db.scalar(select(StoreSnapshot).where(StoreSnapshot.version == 3))
    assert merged.base_version == 1
    assert db.get(Run, run_id).publish_conflicts == ["a"]
    replay = client.post(
        _url(project), json=_proposal(1, run_id, [new_a, b]), headers=auth
    )
    assert replay.json() == {
        "version": 3,
        "written": False,
        "merged": True,
        "conflicts": ["a"],
    }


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


def test_a_link_to_a_folder_holding_an_excluded_path_is_published(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    files = [_entry(".snakemake/log/x.log", b"x")]
    body = _with_entries(_body(1, files), [_link("engine", ".snakemake")])

    assert client.post(_url(project), json=body, headers=editor).status_code == 200


_ADDED_DIR = {"path": "results", "kind": "dir", "mtime_ns": 5, "mode": 493}


@pytest.mark.parametrize(
    ("file", "entries", "written"),
    [
        pytest.param({}, [{"mtime_ns": 99}], False, id="a-rebuilt-folder-mtime"),
        pytest.param({"mtime_ns": 6}, [{}], True, id="a-file-mtime"),
        pytest.param({}, [{}, _ADDED_DIR], True, id="an-added-empty-folder"),
    ],
)
def test_a_proposal_on_current_is_written_only_for_a_real_change(
    *,
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
    file: dict[str, object],
    entries: list[dict[str, object]],
    written: bool,
) -> None:
    a, d = _entry("a", b"a"), _dir("d")
    res = client.post(
        _url(project), json=_with_entries(_body(1, [a]), [d]), headers=editor
    )
    assert res.json()["written"] is True
    auth, run_id = _run_auth(db, project)
    proposed = [{**d, **e} for e in entries]

    res = client.post(
        _url(project),
        json=_with_entries(_proposal(1, run_id, [{**a, **file}]), proposed),
        headers=auth,
    )

    assert res.json()["written"] is written
    if written:
        rows = _current_rows(client, project, auth)
        assert set(rows) == {"a"} | {str(e["path"]) for e in proposed}


def _noop_conflict_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> tuple[dict[str, str], uuid.UUID, dict]:
    auth, run_id, a, _b = _conflict_setup(client, db, project, editor)
    _hub_publishes(db, project, _body(2, [a, _entry("b", b"hub-b")]))
    body = _proposal(1, run_id, [a])
    res = client.post(_url(project), json=body, headers=auth)
    assert res.json()["conflicts"] == ["b"]
    assert res.json()["written"] is False
    return auth, run_id, body


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.COMPLETED])
def test_a_no_op_merge_keeps_its_conflict_and_answers_it_again(
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
    status: RunStatus,
) -> None:
    auth, run_id, body = _noop_conflict_proposal(client, db, project, editor)
    db.expire_all()
    run = db.get(Run, run_id)
    assert run.publish_conflicts == ["b"]
    assert (
        db.scalar(select(StoreSnapshot).where(StoreSnapshot.run_id == run_id)) is None
    )
    run.status = status
    run.completed_at = None if status == RunStatus.RUNNING else utcnow()
    db.commit()

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json() == {
        "version": 2,
        "written": False,
        "merged": True,
        "conflicts": ["b"],
    }


def test_a_replay_of_a_committed_snapshot_over_the_cap_is_refused(
    client: TestClient,
    project: Project,
    editor: dict[str, str],
    cap_files: Callable[[int], None],
) -> None:
    files = [_entry(f"f{i}.txt", b"same") for i in range(3)]
    first = client.post(_url(project), json=_body(1, files), headers=editor)
    assert first.status_code == 200
    cap_files(2)

    replay = client.post(_url(project), json=_body(1, files), headers=editor)

    assert replay.status_code == 422, replay.text
    assert replay.json()["detail"] == "a snapshot holds at most 2 files"


def test_a_proposal_replay_by_run_id_over_the_cap_is_refused(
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

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "a snapshot holds at most 2 files"


def _over_in_files(run_id: uuid.UUID) -> dict:
    return _body(1, [_entry(f"f{i}", b"x") for i in range(3)])


def _over_with_entries(run_id: uuid.UUID) -> dict:
    body = _body(1, [_entry("f", b"x")])
    return _with_entries(body, [_dir("d1"), _dir("d2")])


def _proposal_over_in_files(run_id: uuid.UUID) -> dict:
    return _proposal(0, run_id, [_entry(f"f{i}", b"x") for i in range(3)])


def _proposal_over_in_held(run_id: uuid.UUID) -> dict:
    return _proposal(0, run_id, [_entry("f", b"x")], held=["a", "b", "c"])


@pytest.mark.parametrize(
    "body",
    [
        _over_in_files,
        _over_with_entries,
        _proposal_over_in_files,
        _proposal_over_in_held,
    ],
)
def test_a_body_over_the_cap_is_refused_before_the_path_walk_and_the_lock(
    client: TestClient,
    db: Session,
    project: Project,
    editor: dict[str, str],
    cap_files: Callable[[int], None],
    monkeypatch: pytest.MonkeyPatch,
    body: Callable[[uuid.UUID], dict],
) -> None:
    run_auth, run_id = _run_auth(db, project)
    sent = body(run_id)
    auth = run_auth if "base_version" in sent else editor
    cap_files(2)
    for name in ["_check_path", "lock_project"]:
        monkeypatch.setattr(
            snapshots, name, lambda *_, name=name: pytest.fail(f"called {name}")
        )

    res = client.post(_url(project), json=sent, headers=auth)

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "a snapshot holds at most 2 files"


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


@pytest.mark.parametrize("hub", [False, True], ids=["run-token", "hub"])
def test_a_commit_clears_the_rows_of_chunked_blobs_and_their_parts(
    client: TestClient, bkt: Bucket, db: Session, project: Project, *, hub: bool
) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://x/y",
            "redis_url": "redis://localhost:6379/0",
        },
        store={"part_size": 10},
    )
    auth, run_id = _run_auth(db, project)
    _, other = _run_auth(db, project)
    # Only the hub's own commit carries a run's bundle.
    chunked = [[b"a" * 10, b"b" * 5]] + ([[b"c" * 10, b"d" * 5]] if hub else [])
    blobs = [put_chunked(bkt, pieces) for pieces in chunked]
    parts = [hashlib.sha256(p).hexdigest() for pieces in chunked for p in pieces]
    theirs = [blobs[0], parts[0]]
    db.add_all(
        StorePendingUpload(digest=d, run_id=r)
        for r, digests in ((run_id, [*blobs, *parts]), (other, theirs))
        for d in digests
    )
    db.commit()
    entry = {"path": "a", "hash": blobs[0], "size": 15, "mtime_ns": 5, "mode": 420}
    body = _proposal(0, run_id, [entry], bundle_hash=blobs[1] if hub else None)

    if hub:
        commit_proposal(
            db,
            bkt,
            project.id,
            SnapshotPublish(**body),
            caller_run_id=None,
            acknowledge=True,
        )
    else:
        res = client.post(_url(project), json=body, headers=auth)
        assert res.status_code == 200, res.text

    assert pending(db) == {(d, other) for d in theirs}


def test_a_commit_of_small_files_reads_no_chunk_list(
    client: TestClient,
    bkt: Bucket,
    db: Session,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth, run_id = _run_auth(db, project)
    entry = _entry("a", b"a")
    db.add(StorePendingUpload(digest=str(entry["hash"]), run_id=run_id))
    db.commit()
    monkeypatch.setattr(bkt, "chunk_list", lambda _: pytest.fail("read a chunk list"))

    res = client.post(_url(project), json=_proposal(0, run_id, [entry]), headers=auth)

    assert res.status_code == 200, res.text
    assert pending(db) == set()


def _current_rows(
    client: TestClient, project: Project, auth: dict[str, str]
) -> dict[str, dict]:
    current = client.get(_url(project, "/current"), headers=auth).json()
    return {r["path"]: r for r in current["files"] + current["entries"]}


def test_a_held_path_keeps_the_hubs_row_on_a_same_version_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    a = _entry("a", b"a")
    res = client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_link("latest", "a")]),
        headers=editor,
    )
    assert res.json()["written"] is True
    auth, run_id = _run_auth(db, project)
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


def test_a_held_path_keeps_the_hubs_concurrent_change(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    a, b = _entry("a", b"a"), _entry("b", b"b")
    client.post(
        _url(project),
        json=_with_entries(_body(1, [a, b]), [_link("latest", "a")]),
        headers=editor,
    )
    auth, run_id = _run_auth(db, project)
    _hub_publishes(db, project, _with_entries(_body(2, [a, b]), [_link("latest", "b")]))

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, b, _entry("c", b"c")]), "held": ["latest"]},
        headers=auth,
    )

    assert res.json()["conflicts"] == []
    rows = _current_rows(client, project, auth)
    assert set(rows) == {"a", "b", "c", "latest"}
    assert rows["latest"]["target"] == "b"


def test_a_held_descendant_wins_over_a_proposed_file_above_it(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    a = _entry("a", b"a")
    res = client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_dir("d/empty")]),
        headers=editor,
    )
    assert res.json()["written"] is True
    auth, run_id = _run_auth(db, project)

    res = client.post(
        _url(project),
        json={**_proposal(1, run_id, [a, _entry("d", b"d")]), "held": ["d/empty"]},
        headers=auth,
    )

    assert res.status_code == 200
    assert set(_current_rows(client, project, auth)) == {"a", "d/empty"}


def test_a_held_subtree_wins_over_a_proposed_file_above_it_on_a_stale_proposal(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    a, b = _entry("a", b"a"), _entry("b", b"b")
    client.post(
        _url(project),
        json=_with_entries(_body(1, [a]), [_dir("d/empty")]),
        headers=editor,
    )
    auth, run_id = _run_auth(db, project)
    _hub_publishes(db, project, _with_entries(_body(2, [a, b]), [_dir("d/empty")]))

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
        kw.setdefault("delivery", RunDelivery.PENDING)
        auth, run_id = _token(self.db, self.project, **kw)
        self.runs[run_id] = kw["delivery"]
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
        for run_id, delivery in self.runs.items():
            assert self.db.get(Run, run_id).delivery == delivery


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


def _grace(status: RunStatus, *, delivery: RunDelivery) -> dict[str, object]:
    now = utcnow()
    return {
        "status": status,
        "delivery": delivery,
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


def _version_read(version: str) -> Callable[[Env], Response]:
    return lambda e: e.get(f"/{version}")


def _oversized(field: str) -> Callable[[Env], Response]:
    def send(e: Env) -> Response:
        body = _body(1, [])
        del body["version"]
        return e.post({**body, field: 2**70})

    return send


@pytest.mark.parametrize(
    ("send", "detail"),
    [
        pytest.param(
            lambda e: e.post(_body(1, [GHOST_ROW])),
            "the store lacks these blobs at the stated size: ['g']",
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
                _with_entries(
                    _body(1, [_entry("f.txt", b"same")]), [_dir("d1"), _dir("d2")]
                )
            ),
            "at most 2 files",
            id="publish-more-entries-than-the-cap",
        ),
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
                (str(2**31), "less than or equal to 2147483647"),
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
        pytest.param(
            lambda e: e.post(
                _with_entries(_body(1, [_entry("a", b"a")]), [_link("l", "../x")])
            ),
            "outside the project or excluded",
            id="publish-bad-row",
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
            _token_direct_publish(lambda: {"delivery": RunDelivery.NONE}),
            "a run token publishes only by proposal",
            id="token-direct-publish-while-running",
        ),
        pytest.param(
            _token_direct_publish(
                lambda: _grace(RunStatus.COMPLETED, delivery=RunDelivery.DONE)
            ),
            "a run token publishes only by proposal",
            id="token-direct-publish-in-grace",
        ),
        pytest.param(
            _token_proposal(
                lambda: _grace(RunStatus.COMPLETED, delivery=RunDelivery.DONE)
            ),
            REFUSED,
            id="token-proposal-of-a-delivered-run",
        ),
        pytest.param(
            _token_proposal(
                lambda: _grace(RunStatus.FAILED, delivery=RunDelivery.NONE)
            ),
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
    a = _entry("a", b"a")
    bundle, _ = _put_blob(b"bundle")
    hub = {**_HUB_GIT, "bundle_hash": bundle}
    client.post(_url(project), json=_body(1, [a], **hub), headers=editor)
    auth, run_id = _run_auth(db, project)
    _hub_publishes(db, project, _body(2, [a, _entry("h", b"h")], **hub))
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
    a = dict(_entry("a", b"a"), tracked=True)
    client.post(_url(project), json=_body(1, [a]), headers=editor)
    auth, run_id = _run_auth(db, project)
    _hub_publishes(db, project, _body(2, [a, _entry("h", b"h")]))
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


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"pinned_ref": "r" * 255}, 200),
        ({"pinned_ref": "r" * 256}, 422),
        ({"origin_url": "u" * 2048}, 200),
        ({"origin_url": "u" * 2049}, 422),
        ({"tracked_links": {"k" * 512: "t"}}, 200),
        ({"tracked_links": {"k" * 513: "t"}}, 422),
        ({"tracked_links": {"k": "t" * 1025}}, 422),
        ({"held": ["h" * 513]}, 422),
    ],
    ids=[
        "ref-at",
        "ref-over",
        "origin-at",
        "origin-over",
        "link-path-at",
        "link-path-over",
        "link-target-over",
        "held-over",
    ],
)
def test_snapshot_git_fields_have_size_limits(
    client: TestClient,
    project: Project,
    editor: dict[str, str],
    fields: dict[str, object],
    status: int,
) -> None:
    body = _body(1, [_entry("a", b"a")], **fields)

    res = client.post(_url(project), json=body, headers=editor)

    assert res.status_code == status, res.text[:500]
