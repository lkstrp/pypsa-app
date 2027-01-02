"""The store API over moto: pointers, the object redirect, uploads."""

import base64
import hashlib
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
import requests
from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from limits.aio.storage import MemoryStorage
from sqlalchemy import event, false, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import ORMExecuteState, Session

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.project_files import router as project_files_router
from pypsa_app.backend.api.routes.store import router as store_router
from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.bucket.client import (
    Bucket,
    BucketUnavailableError,
    ChunkList,
    Part,
)
from pypsa_app.backend.database import (
    STORE_JOIN_NAMESPACE,
    STORE_PENDING_NAMESPACE,
    OwnerLock,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.errors import TooManyRequestsError, UnprocessableError
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Run,
    RunDelivery,
    RunStatus,
    StoreGcCandidate,
    StorePendingUpload,
    StorePointer,
    StoreTier,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.store import MAX_SNAPSHOT_FILES, MAX_UPLOAD_PARTS
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store import pending as pending_service
from pypsa_app.backend.services.store.gc import apply_cache_cap
from pypsa_app.backend.services.store.pending import (
    expire_pending,
    live_pending_digests,
)
from tests.backend.api.routes.store.helpers import NAME
from tests.support.bucket import WrappedBucket
from tests.support.hubstore import pending
from tests.support.settings import settings_override
from tests.support.statements import captured_statements
from tests.support.users import add_member, add_user, anonymous, authenticate_as


def _run(db: Session, status: RunStatus = RunStatus.RUNNING, **kw: object) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(project)
    db.commit()
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="wf", status=status, **kw
    )
    db.add(run)
    db.commit()
    return run


@pytest.fixture
def run(db: Session) -> Run:
    return _run(db)


@pytest.fixture
def auth(db: Session, run: Run) -> dict[str, str]:
    token = mint_run_token(db, run.id)
    db.commit()
    return {"Authorization": f"Bearer {token}"}


def _put_blob(bkt: Bucket, data: bytes) -> tuple[str, int]:
    digest = hashlib.sha256(data).hexdigest()
    boto3.client("s3", region_name="us-east-1").put_object(
        Bucket=NAME, Key=f"objects/{digest}", Body=data
    )
    return digest, len(data)


def _file(digest: str, size: int, path: str = "") -> dict[str, object]:
    return {"path": path, "hash": digest, "size": size}


def test_tree_pointer_round_trip(
    client: TestClient, bkt: Bucket, auth: dict[str, str], run: Run, db: Session
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"bb")
    files = [_file(a, sa, "x/a.txt"), _file(b, sb, "b.txt")]

    put = client.put("/store/pointers/tree", json={"files": files}, headers=auth)
    got = client.get("/store/pointers/tree").json()

    assert put.status_code == 200
    assert put.json() == {"written": True}
    assert sorted(got["files"], key=lambda f: f["path"]) == sorted(
        files, key=lambda f: f["path"]
    )
    rows = db.scalars(select(StorePointer)).all()
    assert {(r.producer_run_id, r.tier) for r in rows} == {(run.id, StoreTier.PUBLIC)}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer nope"},
    ],
    ids=["missing", "non-bearer", "empty-bearer", "unknown"],
)
def test_write_needs_a_valid_bearer(
    client: TestClient, bkt: Bucket, headers: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"h")
    r = client.put(
        "/store/pointers/k.nc", json={"files": [_file(digest, size)]}, headers=headers
    )
    assert r.status_code == 401


def test_write_with_an_expired_token_is_401(
    client: TestClient, bkt: Bucket, db: Session
) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://x/y",
            "redis_url": "redis://localhost:6379/0",
        },
        runs={"token_grace": 0},
    )
    done = _run(db, RunStatus.COMPLETED, completed_at=utcnow() - timedelta(hours=1))
    token = mint_run_token(db, done.id)
    db.commit()
    digest, size = _put_blob(bkt, b"e")

    r = client.put(
        "/store/pointers/k.nc",
        json={"files": [_file(digest, size)]},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 401


def test_pointer_write_leaves_an_index_object(
    client: TestClient, bkt: Bucket, auth: dict[str, str], run: Run
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"bb")
    files = [_file(a, sa, "x/a.txt"), _file(b, sb, "b.txt")]

    put = client.put("/store/pointers/tree", json={"files": files}, headers=auth)

    assert put.status_code == 200
    raw = bkt.get_bytes("index/pointers/public/tree.json")
    assert raw is not None
    doc = json.loads(raw)
    assert (doc["tier"], doc["key"]) == ("public", "tree")
    assert doc["run_id"] == str(run.id)
    assert doc["created_at"]
    assert sorted(doc["files"], key=lambda f: f["path"]) == sorted(
        files, key=lambda f: f["path"]
    )


def test_identical_rewrite_leaves_the_index_unchanged(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    a, sa = _put_blob(bkt, b"a")
    url = "/store/pointers/k.nc"
    body = {"files": [_file(a, sa)]}
    client.put(url, json=body, headers=auth)
    key = "index/pointers/public/k.nc.json"
    before = boto3.client("s3", region_name="us-east-1").head_object(
        Bucket=NAME, Key=key
    )

    again = client.put(url, json=body, headers=auth)

    after = boto3.client("s3", region_name="us-east-1").head_object(
        Bucket=NAME, Key=key
    )
    assert again.json() == {"written": False}
    assert after["ETag"] == before["ETag"]
    assert after["LastModified"] == before["LastModified"]


def test_bucket_failure_on_the_index_rolls_back_with_503(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, sa = _put_blob(bkt, b"a")

    def boom(**_: object) -> None:
        raise ClientError({"Error": {"Code": "500"}}, "PutObject")

    monkeypatch.setattr(bkt._client, "put_object", boom)

    put = client.put(
        "/store/pointers/k.nc", json={"files": [_file(a, sa)]}, headers=auth
    )

    assert put.status_code == 503
    assert "bucket is unreachable" in put.json()["detail"]
    assert client.get("/store/pointers/k.nc").status_code == 404


def test_object_redirects_for_a_named_hash_without_a_credential(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"payload")
    client.put(
        "/store/pointers/k.nc", json={"files": [_file(digest, size)]}, headers=auth
    )

    r = client.get(f"/store/objects/{digest}")

    assert r.status_code == 307
    assert f"objects/{digest}" in r.headers["location"]
    assert "Signature" in r.headers["location"]


def test_object_is_404_for_an_unnamed_hash(client: TestClient, bkt: Bucket) -> None:
    digest, _ = _put_blob(bkt, b"orphan")
    assert client.get(f"/store/objects/{digest}").status_code == 404


def test_upload_needs_a_token(app: FastAPI, client: TestClient) -> None:
    anonymous(app)
    r = client.post("/store/uploads", json={"hash": "a" * 64, "size": 1})
    assert r.status_code == 401


def test_upload_single_signs_the_checksum(
    client: TestClient, auth: dict[str, str]
) -> None:
    r = client.post("/store/uploads", json={"hash": "b" * 64, "size": 10}, headers=auth)
    body = r.json()
    assert body["state"] == "single"
    assert "objects/" + "b" * 64 in body["url"]
    query = parse_qs(urlsplit(body["url"]).query)
    assert "x-amz-checksum-sha256" in query["X-Amz-SignedHeaders"][0].split(";")


PART = 10


@pytest.fixture
def small_parts(client: TestClient, auth: dict[str, str]) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://x/y",
            "redis_url": "redis://localhost:6379/0",
        },
        store={"part_size": PART},
    )


def _put_parts(
    client: TestClient, auth: dict[str, str], data: bytes, *, skip: int | None = None
) -> tuple[str, list[str]]:
    """Negotiate and upload the parts of `data`, leaving out part `skip`."""
    digest = hashlib.sha256(data).hexdigest()
    pieces = [data[i : i + PART] for i in range(0, len(data), PART)]
    hashes = [hashlib.sha256(p).hexdigest() for p in pieces]
    r = client.post(
        "/store/uploads/parts",
        json={"hash": digest, "size": len(data), "parts": hashes},
        headers=auth,
    )
    assert r.status_code == 200
    for i, (url, piece, h) in enumerate(zip(r.json()["urls"], pieces, hashes)):
        if url is None or i == skip:
            continue
        checksum = base64.b64encode(bytes.fromhex(h)).decode()
        put = requests.put(
            url, data=piece, headers={"x-amz-checksum-sha256": checksum}, timeout=30
        )
        assert put.status_code == 200
    return digest, hashes


def _complete(
    client: TestClient, auth: dict[str, str], digest: str, size: int, parts: list[str]
) -> requests.Response:
    return client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size, "parts": parts},
        headers=auth,
    )


@pytest.mark.usefixtures("small_parts")
def test_upload_over_the_part_size_negotiates_chunked(
    client: TestClient, auth: dict[str, str]
) -> None:
    r = client.post("/store/uploads", json={"hash": "c" * 64, "size": 11}, headers=auth)
    assert r.status_code == 200
    assert r.json() == {"state": "chunked", "part_size": PART}


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize(
    "path", ["/store/uploads", "/store/uploads/parts", "/store/uploads/complete"]
)
def test_a_run_token_uploads_only_for_its_own_project(
    client: TestClient, db: Session, run: Run, auth: dict[str, str], path: str
) -> None:
    # The wrong part count fails in the service, so a 403 shows the gate ran first.
    body = {"hash": "c" * 64, "size": 25, "parts": ["a" * 64, "b" * 64]}
    foreign = str(_run(db).project_id)
    r = client.post(path, json={**body, "project_id": foreign}, headers=auth)
    assert r.status_code == 403
    assert r.json()["detail"] == "the run token belongs to another project"
    own = {**body, "project_id": str(run.project_id)}
    assert client.post(path, json=own, headers=auth).status_code != 403
    assert client.post(path, json=body, headers=auth).status_code != 403


@pytest.mark.usefixtures("small_parts")
def test_completion_with_a_missing_part_is_422(
    client: TestClient, auth: dict[str, str]
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data, skip=1)
    r = _complete(client, auth, digest, len(data), hashes)

    assert r.status_code == 422
    assert "is not in the bucket" in r.json()["detail"]


@pytest.mark.usefixtures("small_parts")
def test_completion_with_a_short_middle_part_is_422(
    client: TestClient, auth: dict[str, str]
) -> None:
    # The middle part is short, so the sizes sum right but the blob is not chunked.
    pieces = [b"a" * 10, b"b" * 5, b"c" * 10]
    hashes = [hashlib.sha256(p).hexdigest() for p in pieces]
    digest = hashlib.sha256(b"".join(pieces)).hexdigest()
    r = client.post(
        "/store/uploads/parts",
        json={"hash": digest, "size": 25, "parts": hashes},
        headers=auth,
    )
    for url, piece, h in zip(r.json()["urls"], pieces, hashes):
        checksum = base64.b64encode(bytes.fromhex(h)).decode()
        requests.put(
            url, data=piece, headers={"x-amz-checksum-sha256": checksum}, timeout=30
        )
    r = _complete(client, auth, digest, 25, hashes)

    assert r.status_code == 422
    assert "is not a full part" in r.json()["detail"]


@pytest.mark.usefixtures("small_parts")
def test_completion_with_parts_of_other_bytes_is_422(
    client: TestClient, auth: dict[str, str], bkt: Bucket
) -> None:
    claimed = hashlib.sha256(bytes(range(25))).hexdigest()
    _, other = _put_parts(client, auth, bytes(range(1, 26)))

    done = _complete(client, auth, claimed, 25, other)
    again = client.post(
        "/store/uploads", json={"hash": claimed, "size": 25}, headers=auth
    )

    assert done.status_code == 422
    assert "do not hash to the declared sha256" in done.json()["detail"]
    assert bkt.chunk_list(claimed) is None
    assert again.json() == {"state": "chunked", "part_size": PART}


@pytest.mark.usefixtures("small_parts")
def test_completed_chunked_blob_is_present_and_streams(
    client: TestClient, auth: dict[str, str], db: Session, bkt: Bucket
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)

    done = _complete(client, auth, digest, len(data), hashes)
    again = client.post(
        "/store/uploads", json={"hash": digest, "size": len(data)}, headers=auth
    )
    reparts = client.post(
        "/store/uploads/parts",
        json={"hash": digest, "size": len(data), "parts": hashes},
        headers=auth,
    )

    assert done.json() == {"state": "present"}
    assert again.json() == {"state": "present"}
    assert reparts.json() == {"urls": [None, None, None]}
    _publish(client, auth, digest, len(data))
    got = client.get(f"/store/objects/{digest}")
    assert got.status_code == 200
    assert got.content == data
    assert got.headers["content-length"] == str(len(data))


@pytest.mark.usefixtures("small_parts")
def test_completing_over_an_existing_chunked_blob_keeps_its_chunk_list(
    client: TestClient, auth: dict[str, str], bkt: Bucket
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    assert _complete(client, auth, digest, len(data), hashes).status_code == 200
    before = bkt.chunk_list(digest)

    _, other = _put_parts(client, auth, bytes(range(1, 26)))
    done = _complete(client, auth, digest, len(data), other)

    assert done.json() == {"state": "present"}
    assert bkt.chunk_list(digest) == before


@pytest.mark.usefixtures("small_parts")
def test_chunked_blob_with_a_missing_part_is_404(
    client: TestClient, auth: dict[str, str], bkt: Bucket
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    _complete(client, auth, digest, len(data), hashes)
    _publish(client, auth, digest, len(data))
    bkt._client.delete_object(Bucket=NAME, Key=f"objects/{hashes[1]}")

    assert client.get(f"/store/objects/{digest}").status_code == 404


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize("damage", ["part_lost", "list_names_lost_parts"])
def test_a_chunked_blob_missing_a_part_is_refused_until_uploaded_again(
    client: TestClient, auth: dict[str, str], bkt: Bucket, damage: str
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    _complete(client, auth, digest, len(data), hashes)
    _publish(client, auth, digest, len(data))
    if damage == "part_lost":
        bkt.delete_keys([f"objects/{hashes[1]}"])
    else:
        lost = (Part("0" * 64, PART), Part("1" * 64, PART), Part("2" * 64, 5))
        bkt.write_chunk_list(digest, ChunkList(len(data), PART, lost))

    again = client.post(
        "/store/uploads", json={"hash": digest, "size": len(data)}, headers=auth
    )
    named = client.put(
        "/store/pointers/other.nc",
        json={"files": [_file(digest, len(data))]},
        headers=auth,
    )
    _put_parts(client, auth, data)
    repaired = _complete(client, auth, digest, len(data), hashes)

    assert again.json() == {"state": "chunked", "part_size": PART}
    assert named.status_code == 422
    assert repaired.json() == {"state": "present"}
    assert client.get(f"/store/objects/{digest}").content == data


@pytest.mark.usefixtures("small_parts")
def test_completion_losing_a_part_before_the_claim_is_422_and_writes_no_list(
    client: TestClient,
    auth: dict[str, str],
    bkt: Bucket,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    real = bkt.iter_blob

    def read_then_lose(h: str) -> Iterator[bytes]:
        yield from real(h)
        if h == hashes[-1]:
            bkt.delete_keys([f"objects/{hashes[0]}"])

    monkeypatch.setattr(bkt, "iter_blob", read_then_lose)

    done = _complete(client, auth, digest, len(data), hashes)

    assert done.status_code == 422
    assert "a part left the bucket" in done.json()["detail"]
    assert bkt.chunk_list(digest) is None


@pytest.mark.usefixtures("small_parts")
def test_completion_holds_the_join_lock_until_the_chunk_list_is_written(
    client: TestClient,
    auth: dict[str, str],
    bkt: Bucket,
    db: Session,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _needs_postgres(db)
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    # A due candidate makes the claim write, so a commit there would show.
    db.add(StoreGcCandidate(digest=hashes[0], first_unreachable_at=utcnow()))
    db.commit()
    real = bkt.write_chunk_list
    free: list[bool] = []

    def write(d: str, chunks: ChunkList) -> None:
        with new_session() as other:
            lock = OwnerLock(STORE_JOIN_NAMESPACE, run.project_id)
            free.append(try_advisory_xact_lock(other, lock))
        real(d, chunks)

    monkeypatch.setattr(bkt, "write_chunk_list", write)

    assert _complete(client, auth, digest, len(data), hashes).status_code == 200
    assert free == [False]


@pytest.mark.usefixtures("small_parts")
def test_completion_from_another_project_keeps_a_published_chunk(
    client: TestClient, auth: dict[str, str], bkt: Bucket, db: Session
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    _complete(client, auth, digest, len(data), hashes)
    _publish(client, auth, digest, len(data))
    other = mint_run_token(db, _run(db).id)
    db.commit()

    r = client.post(
        "/store/uploads/complete",
        json={"hash": hashes[1], "size": 999},
        headers={"Authorization": f"Bearer {other}"},
    )

    assert r.status_code == 422
    assert "does not have the declared size" in r.json()["detail"]
    assert bkt.head(hashes[1]) == PART
    assert client.get(f"/store/objects/{digest}").status_code != 404


def test_single_put_with_the_checksum_lands_and_completes(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    data = b"x" * 1024
    digest = hashlib.sha256(data).hexdigest()
    start = client.post(
        "/store/uploads", json={"hash": digest, "size": len(data)}, headers=auth
    ).json()
    assert start["state"] == "single"
    checksum = base64.b64encode(bytes.fromhex(digest)).decode()
    resp = requests.put(
        start["url"],
        data=data,
        headers={"x-amz-checksum-sha256": checksum},
        timeout=30,
    )
    assert resp.status_code == 200

    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": len(data)},
        headers=auth,
    )

    assert r.status_code == 200
    assert r.json() == {"state": "present"}
    assert bkt.head(digest) == len(data)


def _publish(client: TestClient, auth: dict[str, str], digest: str, size: int) -> None:
    r = client.put(
        "/store/pointers/pub.nc", json={"files": [_file(digest, size)]}, headers=auth
    )
    assert r.status_code == 200


@contextmanager
def _stale_name_check(*tables: str) -> Iterator[None]:
    """Make the next read of each table come back empty, as in a concurrent race."""
    pending = set(tables or ("store_names", "store_pointers"))

    def empty(state: ORMExecuteState) -> object:
        if not state.is_select:
            return None
        table = next((t for t in pending if t in str(state.statement)), None)
        if table is None:
            return None
        pending.remove(table)
        return state.invoke_statement(statement=state.statement.where(false()))

    event.listen(Session, "do_orm_execute", empty)
    try:
        yield
    finally:
        event.remove(Session, "do_orm_execute", empty)


def _blob_bodies(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> dict[str, tuple[str, int]]:
    """A stored blob, one a public pointer names, and one absent from the bucket."""
    plain = _put_blob(bkt, b"abc")
    published = _put_blob(bkt, b"published")
    _publish(client, auth, *published)
    return {"plain": plain, "published": published, "absent": ("a" * 64, 3)}


PUT_POINTER = ("PUT", "/store/pointers/t")
UPLOAD = ("POST", "/store/uploads")
PARTS = ("POST", "/store/uploads/parts")
COMPLETE = ("POST", "/store/uploads/complete")
OVER_CAP = [f"{i:064x}" for i in range(MAX_UPLOAD_PARTS + 1)]


def _pointer(blob: str, path: str = "", size_delta: int = 0) -> Callable:
    def body(b: dict[str, tuple[str, int]]) -> dict[str, object]:
        digest, size = b[blob]
        return {"files": [_file(digest, size + size_delta, path)]}

    return body


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize(
    ("endpoint", "body", "detail"),
    [
        (PUT_POINTER, _pointer("absent"), "the bucket does not hold"),
        (PUT_POINTER, _pointer("plain", size_delta=1), "the bucket does not hold"),
        *[
            (PUT_POINTER, _pointer("plain", path=p), f"invalid tree path {p!r}")
            for p in ["../x", "/abs", "a//b", "a/../b", "."]
        ],
        (
            PARTS,
            lambda _: {"hash": "c" * 64, "size": 25, "parts": ["a" * 64, "b" * 64]},
            "the part count does not match",
        ),
        (
            PARTS,
            lambda _: {"hash": "c" * 64, "size": PART, "parts": ["a" * 64]},
            "at most one part is uploaded as a single object",
        ),
        (
            PARTS,
            lambda _: {
                "hash": "c" * 64,
                "size": PART * len(OVER_CAP),
                "parts": OVER_CAP,
            },
            "at most 10000 items",
        ),
        (
            COMPLETE,
            lambda _: {
                "hash": "c" * 64,
                "size": PART * len(OVER_CAP),
                "parts": OVER_CAP,
            },
            "at most 10000 items",
        ),
        (
            COMPLETE,
            lambda b: {"hash": b["plain"][0], "size": b["plain"][1] + 5},
            "does not have the declared size",
        ),
        (
            COMPLETE,
            lambda b: {"hash": b["published"][0], "size": b["published"][1] + 5},
            "does not have the declared size",
        ),
        (
            UPLOAD,
            lambda b: {"hash": b["published"][0], "size": b["published"][1] + 1},
            "a public pointer names this object at another size",
        ),
    ],
    ids=[
        "pointer-absent-blob",
        "pointer-different-size",
        *["pointer-path-" + p for p in ["../x", "/abs", "a//b", "a/../b", "."]],
        "parts-wrong-count",
        "parts-single-part-size",
        "parts-over-the-cap",
        "complete-over-the-cap",
        "complete-size-mismatch",
        "complete-published-size-mismatch",
        "upload-published-hash-at-another-size",
    ],
)
def test_a_refused_request_is_422(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    endpoint: tuple[str, str],
    body: Callable,
    detail: str,
) -> None:
    blobs = _blob_bodies(client, bkt, auth)
    method, url = endpoint

    r = client.request(method, url, json=body(blobs), headers=auth)

    assert r.status_code == 422
    assert detail in str(r.json()["detail"])
    assert client.get("/store/pointers/t").status_code == 404
    for digest, size in (blobs["plain"], blobs["published"]):
        assert bkt.head(digest) == size


def test_a_pointer_over_the_file_limit_is_refused_before_the_bucket(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    counting = _CountingBucket(bkt)
    bucket_client.install(counting)
    files = [_file("a" * 64, 1, f"f{i}") for i in range(MAX_SNAPSHOT_FILES + 1)]

    r = client.put("/store/pointers/t", json={"files": files}, headers=auth)

    assert r.status_code == 422
    assert "at most 100000 items" in str(r.json()["detail"])
    assert counting.calls == []


def test_a_lookup_reads_only_the_columns_it_answers_from(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    _publish(client, auth, *_put_blob(bkt, b"lean"))

    with captured_statements() as captured:
        assert client.get("/store/pointers/pub.nc").status_code == 200

    statements = [sql for sql, _ in captured.touching("store_pointers")]
    assert [sql.split()[0] for sql in statements] == ["SELECT", "UPDATE"]
    for column in ["producer_run_id", "mtime_ns", "snapshot_id", "store_pointers.id"]:
        assert not any(column in sql for sql in statements), column


@pytest.mark.parametrize("name", ["..", "."])
def test_dot_names_are_refused(
    client: TestClient, bkt: Bucket, auth: dict[str, str], name: str
) -> None:
    digest, size = _put_blob(bkt, b"d")
    r = client.put(
        f"/store/pointers/{name}", json={"files": [_file(digest, size)]}, headers=auth
    )
    assert r.status_code in (404, 422)


@pytest.mark.parametrize(
    ("first", "second", "race", "detail"),
    [
        ("a", "b", nullcontext, "the name already points at other files"),
        ("a", "tree", _stale_name_check, "the name already points at other files"),
        ("tree", "a", _stale_name_check, "the name already points at other files"),
    ],
    ids=["rewrite-other-content", "race-file-then-tree", "race-tree-then-file"],
)
def test_a_pointer_name_taken_by_another_write_is_409(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    first: str,
    second: str,
    race: Callable[[], AbstractContextManager],
    detail: str,
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"b")
    bodies = {
        "a": {"files": [_file(a, sa)]},
        "b": {"files": [_file(b, sb)]},
        "tree": {"files": [_file(a, sa, "a")]},
    }
    url = "/store/pointers/x"
    assert client.put(url, json=bodies[first], headers=auth).status_code == 200

    with race():
        r = client.put(url, json=bodies[second], headers=auth)

    assert r.status_code == 409
    assert detail in str(r.json()["detail"])
    assert client.get(url).json()["files"] == bodies[first]["files"]


@pytest.mark.parametrize(
    "stale",
    [("store_pointers",), ("store_names", "store_pointers")],
    ids=["rows-unseen", "name-unseen"],
)
def test_racing_identical_rewrite_is_not_written(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    stale: tuple[str, ...],
) -> None:
    digest, size = _put_blob(bkt, b"d")
    body = {"files": [_file(digest, size, "a")]}
    client.put("/store/pointers/x", json=body, headers=auth)

    with _stale_name_check(*stale):
        r = client.put("/store/pointers/x", json=body, headers=auth)

    assert r.status_code == 200
    assert r.json() == {"written": False}


def _evict(db: Session) -> None:
    settings_override(mode="server", store={"cache_cap_bytes": 0})
    assert apply_cache_cap(db).pointers == 1
    settings_override(mode="server", store={"cache_cap_bytes": None})


def test_an_evicted_name_takes_only_the_files_it_held(
    client: TestClient, bkt: Bucket, auth: dict[str, str], db: Session
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"bb")
    url = "/store/pointers/x"
    held = {"files": [_file(a, sa, "p"), _file(b, sb, "q")]}
    client.put(url, json=held, headers=auth)
    _evict(db)
    assert client.get(url).status_code == 404

    other_blob = client.put(url, json={"files": [_file(b, sb)]}, headers=auth)
    other_paths = client.put(
        url, json={"files": [_file(a, sa, "q"), _file(b, sb, "p")]}, headers=auth
    )
    same = client.put(url, json={"files": held["files"][::-1]}, headers=auth)

    assert (other_blob.status_code, other_paths.status_code) == (409, 409)
    assert same.json() == {"written": True}
    assert len(client.get(url).json()["files"]) == 2
    assert bkt.get_bytes("index/pointers/public/x.json") is not None


def test_two_writers_restoring_an_evicted_name_write_it_once(
    client: TestClient, bkt: Bucket, auth: dict[str, str], db: Session
) -> None:
    digest, size = _put_blob(bkt, b"d")
    body = {"files": [_file(digest, size)]}
    client.put("/store/pointers/x", json=body, headers=auth)
    _evict(db)
    client.put("/store/pointers/x", json=body, headers=auth)

    with _stale_name_check("store_pointers"):
        r = client.put("/store/pointers/x", json=body, headers=auth)

    assert r.json() == {"written": False}
    assert len(db.scalars(select(StorePointer)).all()) == 1


def test_a_pointer_over_the_cache_cap_is_422(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    a, sa = _put_blob(bkt, b"aaaa")
    b, sb = _put_blob(bkt, b"b")
    settings_override(mode="server", store={"cache_cap_bytes": sa})

    over = client.put(
        "/store/pointers/over",
        json={"files": [_file(a, sa, "p"), _file(b, sb, "q")]},
        headers=auth,
    )
    twice = client.put(
        "/store/pointers/twice",
        json={"files": [_file(a, sa, "p"), _file(a, sa, "q")]},
        headers=auth,
    )

    assert over.status_code == 422
    assert "cache cap" in over.json()["detail"]
    assert client.get("/store/pointers/over").status_code == 404
    assert twice.status_code == 200


def test_a_run_presign_records_the_digest_for_the_run(
    client: TestClient, db: Session, run: Run, auth: dict[str, str]
) -> None:
    body = {"hash": "b" * 64, "size": 10}

    client.post("/store/uploads", json=body, headers=auth)
    client.post("/store/uploads", json=body, headers=auth)

    assert pending(db) == {("b" * 64, run.id)}


@pytest.mark.usefixtures("small_parts")
def test_part_presign_records_the_blob_and_each_part(
    client: TestClient, db: Session, run: Run, auth: dict[str, str]
) -> None:
    data = b"0123456789abcdefghijklmno"
    digest, parts = _put_parts(client, auth, data)

    assert pending(db) == {(h, run.id) for h in [digest, *parts]}


def test_a_pointer_write_clears_the_pending_row(
    client: TestClient, bkt: Bucket, db: Session, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"named")
    client.post("/store/uploads", json={"hash": digest, "size": 99}, headers=auth)
    assert len(pending(db)) == 1

    r = client.put(
        "/store/pointers/n", json={"files": [_file(digest, size)]}, headers=auth
    )

    assert r.status_code == 200
    assert pending(db) == set()


def test_pending_rows_expire_with_the_run_token(db: Session, run: Run) -> None:
    now = utcnow()
    db.add_all([StorePendingUpload(digest="a" * 64, run_id=run.id)])
    db.commit()

    def kept(at: datetime) -> set[str]:
        expire_pending(db, at)
        return set(live_pending_digests(db, at))

    assert kept(now) == {"a" * 64}  # run still running

    run.status = RunStatus.COMPLETED
    run.completed_at = now
    db.commit()
    assert kept(now) == {"a" * 64}  # inside the grace
    run.delivery = RunDelivery.PENDING
    db.commit()
    assert kept(now + timedelta(days=9)) == {"a" * 64}
    run.delivery = RunDelivery.NONE
    db.commit()
    assert kept(now + timedelta(hours=2)) == set()
    assert pending(db) == set()


def test_expiry_drops_a_finished_runs_rows_and_keeps_a_live_ones(
    db: Session, run: Run
) -> None:
    now = utcnow()
    done = _run(db, RunStatus.FAILED)  # no completed_at
    db.add_all(
        [
            StorePendingUpload(digest="a" * 64, run_id=run.id),
            StorePendingUpload(digest="a" * 64, run_id=done.id),
            StorePendingUpload(digest="b" * 64, run_id=done.id),
        ]
    )
    db.commit()

    assert expire_pending(db, now) == 2
    assert pending(db) == {("a" * 64, run.id)}


@pytest.fixture
def pending_limit(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Lower the pending upload limit of a run, from the call on."""

    def cap(limit: int) -> None:
        monkeypatch.setattr(pending_service, "MAX_PENDING_UPLOADS", limit)

    return cap


def test_an_upload_over_the_pending_limit_is_422(
    client: TestClient,
    bkt: Bucket,
    db: Session,
    auth: dict[str, str],
    pending_limit: Callable[[int], None],
) -> None:
    pending_limit(2)

    def upload(char: str) -> requests.Response:
        body = {"hash": char * 64, "size": 1}
        return client.post("/store/uploads", json=body, headers=auth)

    assert [upload("a").status_code, upload("b").status_code] == [200, 200]

    over = upload("c")

    assert over.status_code == 422
    assert over.json()["detail"] == "a run holds at most 2 pending uploads"
    assert {d for d, _ in pending(db)} == {"a" * 64, "b" * 64}
    assert upload("a").status_code == 200


@pytest.mark.usefixtures("small_parts")
def test_part_urls_over_the_pending_limit_are_422(
    client: TestClient,
    bkt: Bucket,
    db: Session,
    auth: dict[str, str],
    pending_limit: Callable[[int], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def parts(data: bytes) -> requests.Response:
        hashes = [
            hashlib.sha256(data[i : i + PART]).hexdigest()
            for i in range(0, len(data), PART)
        ]
        body = {"hash": hashlib.sha256(data).hexdigest(), "size": len(data)}
        return client.post(
            "/store/uploads/parts", json={**body, "parts": hashes}, headers=auth
        )

    pending_limit(3)
    assert parts(bytes(range(20))).status_code == 200
    before = pending(db)

    with monkeypatch.context() as m:
        m.setattr(bkt, "head", lambda _: pytest.fail("headed a part"))
        over = parts(bytes(range(20, 40)))

    assert over.status_code == 422
    assert over.json()["detail"] == "a run holds at most 3 pending uploads"
    assert pending(db) == before
    assert parts(bytes(range(20))).status_code == 200


def _chunked_upload(
    client: TestClient, auth: dict[str, str], data: bytes
) -> tuple[str, list[str]]:
    digest, hashes = _put_parts(client, auth, data)
    assert _complete(client, auth, digest, len(data), hashes).status_code == 200
    return digest, hashes


@pytest.mark.usefixtures("small_parts")
def test_a_pointer_write_clears_the_rows_of_a_chunked_blob_and_its_parts(
    client: TestClient, db: Session, run: Run, auth: dict[str, str]
) -> None:
    other = _run(db)
    other_auth = {"Authorization": f"Bearer {mint_run_token(db, other.id)}"}
    db.commit()
    data = bytes(range(25))
    _chunked_upload(client, other_auth, data)
    digest, _ = _chunked_upload(client, auth, data)
    theirs = {row for row in pending(db) if row[1] == other.id}
    assert len(theirs) == 4

    r = client.put(
        "/store/pointers/n", json={"files": [_file(digest, len(data))]}, headers=auth
    )

    assert r.status_code == 200
    assert pending(db) == theirs


@pytest.mark.usefixtures("small_parts")
def test_a_bucket_error_on_the_part_lookup_leaves_the_part_rows_to_expire(
    client: TestClient,
    bkt: Bucket,
    db: Session,
    run: Run,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = bytes(range(25))
    digest, hashes = _chunked_upload(client, auth, data)

    real, calls = bkt.chunk_list, []

    def down_after_the_size_check(digest: str) -> ChunkList | None:
        calls.append(digest)
        if len(calls) > 1:
            msg = "down"
            raise BucketUnavailableError(msg)
        return real(digest)

    monkeypatch.setattr(bkt, "chunk_list", down_after_the_size_check)

    r = client.put(
        "/store/pointers/n", json={"files": [_file(digest, len(data))]}, headers=auth
    )

    assert r.status_code == 200
    assert pending(db) == {(h, run.id) for h in hashes}
    warning = next(rec for rec in caplog.records if rec.levelname == "WARNING")
    assert warning.exc_info
    assert str(run.id) in warning.getMessage()


@pytest.mark.usefixtures("small_parts")
def test_a_blob_of_identical_parts_completes(
    client: TestClient, auth: dict[str, str]
) -> None:
    data = b"\0" * PART * 3 + b"tail"
    digest, hashes = _put_parts(client, auth, data)
    assert len(set(hashes)) == 2

    r = _complete(client, auth, digest, len(data), hashes)

    assert r.json() == {"state": "present"}
    _publish(client, auth, digest, len(data))
    assert client.get(f"/store/objects/{digest}").content == data


LIMIT = PART * 2 + 5


@pytest.fixture
def small_blobs(client: TestClient, auth: dict[str, str]) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://x/y",
            "redis_url": "redis://localhost:6379/0",
        },
        store={"part_size": PART, "max_blob_bytes": LIMIT},
    )


BUSY = "an upload of this project is being completed, try again"


def _needs_postgres(db: Session) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")


def test_announcements_of_one_run_count_their_pending_rows_in_turn(
    bkt: Bucket, db: Session, run: Run
) -> None:
    _needs_postgres(db)
    lock = OwnerLock(STORE_PENDING_NAMESPACE, run.id)
    with new_session() as holder, new_session() as other:
        assert try_advisory_xact_lock(holder, lock)
        other.execute(text("SET LOCAL lock_timeout = '50ms'"))
        with pytest.raises(OperationalError, match="lock timeout"):
            pending_service.record_pending(other, bkt, ["a" * 64], run.id)


@contextmanager
def _joining(project_id: uuid.UUID) -> Iterator[Session]:
    """Hold the project's join lock, as another completion does."""
    with new_session() as holder:
        lock = OwnerLock(STORE_JOIN_NAMESPACE, project_id)
        assert try_advisory_xact_lock(holder, lock)
        yield holder


class _CountingBucket(WrappedBucket):
    def __init__(self, real: Bucket) -> None:
        super().__init__(real)
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        self.calls.append(name)
        return super().__getattr__(name)


@pytest.mark.usefixtures("small_blobs")
@pytest.mark.parametrize(
    ("route", "extra"),
    [
        ("/store/uploads", {}),
        ("/store/uploads/parts", {"parts": ["a" * 64] * 3}),
        ("/store/uploads/complete", {}),
        ("/store/uploads/complete", {"parts": ["a" * 64] * 3}),
        ("/store/uploads/complete", {"parts": ["a" * 64] * MAX_UPLOAD_PARTS}),
    ],
    ids=["upload", "parts", "complete", "complete-chunked", "repeated-part"],
)
def test_a_blob_over_the_limit_is_refused_before_the_bucket(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    route: str,
    extra: dict[str, list[str]],
) -> None:
    counting = _CountingBucket(bkt)
    bucket_client.install(counting)
    # The repeated part claims the size its 10,000 parts would add up to.
    size = max(LIMIT + 1, len(extra.get("parts", [])) * PART)

    r = client.post(route, json={"hash": "c" * 64, "size": size, **extra}, headers=auth)

    assert r.status_code == 422
    assert r.json()["detail"] == f"a blob holds at most {LIMIT} bytes"
    assert counting.calls == []


@pytest.mark.usefixtures("small_blobs")
def test_a_blob_at_the_limit_uploads(client: TestClient, auth: dict[str, str]) -> None:
    data = b"a" * PART + b"b" * PART + b"c" * 5
    body = {"hash": hashlib.sha256(data).hexdigest(), "size": LIMIT}

    negotiated = client.post("/store/uploads", json=body, headers=auth)
    digest, hashes = _put_parts(client, auth, data)
    completed = _complete(client, auth, digest, LIMIT, hashes)
    single = client.post("/store/uploads/complete", json=body, headers=auth)

    assert negotiated.json() == {"state": "chunked", "part_size": PART}
    assert completed.json() == {"state": "present"}
    assert single.json() == {"state": "present"}


@pytest.mark.usefixtures("small_blobs")
def test_the_hub_store_refuses_a_blob_over_the_limit(
    db: Session, bkt: Bucket, run: Run
) -> None:
    store = HubStore(lambda: nullcontext(db), bkt, run.project_id)

    with pytest.raises(UnprocessableError, match=f"at most {LIMIT} bytes"):
        store.request_upload("c" * 64, LIMIT + 1)


@pytest.mark.usefixtures("small_parts")
def test_the_parts_route_is_rate_limited(
    app: FastAPI, client: TestClient, auth: dict[str, str]
) -> None:
    _limit_expensive(app)
    body = {"hash": "c" * 64, "size": 11, "parts": ["a" * 64, "b" * 64]}

    codes = [
        client.post("/store/uploads/parts", json=body, headers=auth).status_code
        for _ in range(2)
    ]

    assert codes[-1] == 429, codes


@pytest.mark.usefixtures("small_parts")
def test_a_chunked_completion_is_rate_limited_but_a_single_one_is_not(
    app: FastAPI, client: TestClient, auth: dict[str, str]
) -> None:
    _limit_expensive(app)
    single = {"hash": "c" * 64, "size": 1}
    chunked = {**single, "parts": ["a" * 64]}

    singles = [
        client.post("/store/uploads/complete", json=single, headers=auth).status_code
        for _ in range(3)
    ]
    chunks = [
        client.post("/store/uploads/complete", json=chunked, headers=auth).status_code
        for _ in range(2)
    ]

    assert 429 not in singles, singles
    assert chunks[-1] == 429, chunks


def _limit_expensive(app: FastAPI) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://x/y",
            "redis_url": "redis://localhost:6379/0",
            "ratelimit_expensive": "1/minute",
        },
        store={"part_size": PART},
    )
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize("route", ["parts", "complete"])
def test_two_runs_from_one_ip_have_separate_budgets(
    app: FastAPI, client: TestClient, db: Session, auth: dict[str, str], route: str
) -> None:
    _limit_expensive(app)
    other_auth = {"Authorization": f"Bearer {mint_run_token(db, _run(db).id)}"}
    db.commit()
    body = {"hash": "c" * 64, "size": 11, "parts": ["a" * 64, "b" * 64]}

    codes = [
        client.post(f"/store/uploads/{route}", json=body, headers=h).status_code
        for h in (auth, other_auth)
    ]

    assert codes == [{"parts": 200, "complete": 422}[route]] * 2


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize("route", ["parts", "complete"])
def test_a_refused_call_spends_no_budget(
    app: FastAPI, client: TestClient, db: Session, auth: dict[str, str], route: str
) -> None:
    _limit_expensive(app)
    foreign = str(_run(db).project_id)
    db.commit()
    body = {"hash": "c" * 64, "size": 11, "parts": ["a" * 64, "b" * 64]}

    url = f"/store/uploads/{route}"

    refused = client.post(url, json={**body, "project_id": foreign}, headers=auth)
    allowed = client.post(url, json=body, headers=auth)

    assert refused.status_code == 403
    assert "belongs to another project" in refused.json()["detail"]
    assert allowed.status_code == {"parts": 200, "complete": 422}[route], allowed.text


def _proposal(**kw: object) -> dict[str, object]:
    return {
        "base_version": 0,
        "refs_digest": "a" * 64,
        "cause": "run",
        "files": [],
        **kw,
    }


def _write(
    client: TestClient, route: str, run: Run, auth: dict[str, str], digest: str = ""
) -> Response:
    if route == "pointer":
        files = [_file(digest, 1)]
        return client.put("/store/pointers/p", json={"files": files}, headers=auth)
    url = f"/store/projects/{run.project_id}/snapshots"
    return client.post(url, json=_proposal(run_id=str(run.id)), headers=auth)


@pytest.mark.parametrize("route", ["snapshot", "pointer"])
def test_publishes_and_pointer_writes_are_limited_per_run(
    app: FastAPI,
    client: TestClient,
    bkt: Bucket,
    db: Session,
    run: Run,
    auth: dict[str, str],
    route: str,
) -> None:
    _limit_expensive(app)
    digest, _ = _put_blob(bkt, b"a")
    other = _run(db)
    other_auth = {"Authorization": f"Bearer {mint_run_token(db, other.id)}"}
    db.commit()

    first = _write(client, route, run, auth, digest).status_code
    second = _write(client, route, run, auth, digest).status_code
    from_the_same_ip = _write(client, route, other, other_auth, digest).status_code

    assert (first, second, from_the_same_ip) == (200, 429, 200)


@pytest.mark.parametrize(
    ("refused_body", "status"),
    [({"base_version": None}, 422), ({"cause": "template"}, 403)],
    ids=["no-base-version", "template"],
)
def test_a_refused_publish_spends_no_budget(
    app: FastAPI,
    client: TestClient,
    bkt: Bucket,
    run: Run,
    auth: dict[str, str],
    refused_body: dict[str, object],
    status: int,
) -> None:
    _limit_expensive(app)
    url = f"/store/projects/{run.project_id}/snapshots"

    body = _proposal(run_id=str(run.id), **refused_body)

    refused = client.post(url, json=body, headers=auth)
    allowed = _write(client, "snapshot", run, auth)

    assert refused.status_code == status, refused.text
    assert allowed.status_code == 200, allowed.text


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize("caller", ["run", "session"])
def test_a_chunked_completion_waits_for_the_projects_other_join(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    run: Run,
    db: Session,
    caller: str,
) -> None:
    _needs_postgres(db)
    data = b"0123456789abcdefghij!"
    digest, hashes = _put_parts(client, auth, data)
    body = {"hash": digest, "size": len(data), "parts": hashes}
    headers = auth
    if caller == "session":
        headers, body["project_id"] = {}, str(run.project_id)
    counting = _CountingBucket(bkt)

    with _joining(run.project_id) as holder:
        bucket_client.install(counting)
        refused = client.post("/store/uploads/complete", json=body, headers=headers)
        calls = list(counting.calls)
        holder.commit()
        passed = client.post("/store/uploads/complete", json=body, headers=headers)

    assert refused.status_code == 429
    assert refused.json() == {"detail": BUSY}
    assert refused.headers["Retry-After"] == "30"
    assert calls == []
    assert passed.json() == {"state": "present"}


def test_a_completion_without_parts_ignores_the_join_lock(
    client: TestClient, bkt: Bucket, auth: dict[str, str], run: Run
) -> None:
    digest, size = _put_blob(bkt, b"whole")

    with _joining(run.project_id):
        r = client.post(
            "/store/uploads/complete",
            json={"hash": digest, "size": size},
            headers=auth,
        )

    assert r.status_code == 200


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize("released_after", [1, None], ids=["released", "held"])
def test_the_hub_store_waits_for_the_projects_other_join(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    run: Run,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    released_after: int | None,
) -> None:
    _needs_postgres(db)
    data = b"0123456789abcdefghij!"
    digest, hashes = _put_parts(client, auth, data)
    open_sessions: list[Session] = []
    sleeps: list[tuple[float, int]] = []

    @contextmanager
    def factory() -> Iterator[Session]:
        with new_session() as session:
            open_sessions.append(session)
            try:
                yield session
            finally:
                open_sessions.remove(session)

    store = HubStore(factory, bkt, run.project_id)

    with _joining(run.project_id) as holder:

        def sleep(seconds: float) -> None:
            sleeps.append((seconds, len(open_sessions)))
            if len(sleeps) == released_after:
                holder.commit()

        monkeypatch.setattr("time.sleep", sleep)
        if released_after is None:
            with pytest.raises(TooManyRequestsError):
                store.complete_upload(digest, len(data), hashes)
        else:
            store.complete_upload(digest, len(data), hashes)

    assert sleeps == [(30, 0)] * (released_after or 20)
    assert (bkt.head_blob(digest) == len(data)) is (released_after is not None)


@pytest.mark.usefixtures("small_blobs")
@pytest.mark.parametrize(
    "routers", [((store_router, "/store"), (project_files_router, "/projects"))]
)
def test_a_run_publishes_a_chunked_blob_of_identical_parts(
    client: TestClient, app: FastAPI, db: Session
) -> None:
    run = _run(db, delivery=RunDelivery.PENDING)
    auth = {"Authorization": f"Bearer {mint_run_token(db, run.id)}"}
    db.commit()
    viewer = add_user(db)
    add_member(db, db.get(Project, run.project_id), viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    data = b"\0" * PART * 2 + b"tail"

    digest, hashes = _put_parts(client, auth, data)
    assert len(set(hashes)) < len(hashes)
    assert _complete(client, auth, digest, len(data), hashes).status_code == 200
    file = {"path": "out.bin", "hash": digest, "size": len(data)}
    proposal = {
        "base_version": 0,
        "bundle_hash": None,
        "refs_digest": "a" * 64,
        "origin_url": None,
        "pinned_ref": None,
        "run_id": str(run.id),
        "cause": "run",
        "files": [{**file, "mtime_ns": 5, "mode": 420}],
    }
    url = f"/store/projects/{run.project_id}/snapshots"
    published = client.post(url, json=proposal, headers=auth)

    assert published.status_code == 200, published.text
    assert pending(db) == set()
    listing = client.get(f"/projects/{run.project_id}/files", params={"at": "v1"})
    assert listing.status_code == 200, listing.text
    assert [(e["name"], e["digest"]) for e in listing.json()["entries"]] == [
        ("out.bin", digest)
    ]

    over = b"\0" * PART + data
    body = {"hash": hashlib.sha256(over).hexdigest(), "size": len(over)}
    refused = client.post("/store/uploads", json=body, headers=auth)

    assert refused.status_code == 422
    assert refused.json()["detail"] == f"a blob holds at most {LIMIT} bytes"
