"""Mint file links through the api and follow them into the file host."""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from starlette.testclient import TestClient

from pypsa_app.backend.filehost.app import create_file_host_app
from pypsa_app.backend.filehost.tokens import verify
from pypsa_app.backend.models import (
    SnapshotCause,
    SnapshotEntryKind,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreSnapshotEntry,
    StoreTier,
)
from pypsa_app.backend.settings import current
from pypsa_app.backend.workdir.paths import content_store

if TYPE_CHECKING:
    from fastapi import FastAPI
    from httpx2 import Response
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run


def get_link(
    app: FastAPI, project: Project, path: str, at: str = "", as_: str = "download"
) -> dict[str, Any]:
    """The unfollowed redirect: `{url, claims}` on 307, else `{status, **json}`."""
    # The client would resolve `..` itself, an encoded one reaches the route.
    res = TestClient(app).get(
        f"/projects/{project.id}/files/{path.replace('..', '%2e%2e')}",
        params={"at": at, "as": as_},
        follow_redirects=False,
    )
    if res.status_code != 307:
        return {"status": res.status_code, **res.json()}
    url = res.headers["location"]
    token = urlsplit(url).path.split("/")[1]
    claims = verify(token, current().file_host_keyring, time.time())
    return {"url": url, "claims": claims}


def file_host_client(origin: str | None = None) -> TestClient:
    """The file-host app as the listener builds it, called in-process."""
    s = current()
    base = origin or "http://localhost:8001"
    app = create_file_host_app(
        base_url=base,
        app_origins=s.app_origins,
        keys=s.file_host_keyring,
        code_hosts=s.store.file_host_code_hosts,
        data_hosts=s.store.file_host_data_hosts,
    )
    return TestClient(app, base_url=base)


def follow(client: TestClient, url: str, **headers: str) -> Response:
    """GET a minted URL with the Host header taken from it."""
    parts = urlsplit(url)
    return client.get(parts.path, headers={"host": parts.netloc, **headers})


def add_snapshot(
    db: Session,
    project: Project,
    files: dict[str, bytes],
    *,
    version: int,
    run: Run | None = None,
) -> StoreSnapshot:
    """A snapshot row of `project` whose blobs sit in the hub tier."""
    store = content_store()
    snapshot = StoreSnapshot(
        id=uuid.uuid4(),
        project_id=project.id,
        version=version,
        base_version=version - 1,
        run_id=run.id if run else None,
        cause=SnapshotCause.WRITE,
    )
    db.add(snapshot)
    db.flush()
    for path, data in files.items():
        digest = hashlib.sha256(data).hexdigest()
        tmp = store.tmp_dir() / f"seed-{digest}"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        store.put(tmp, move=True)
        db.add(
            StorePointer(
                tier=StoreTier.PUBLIC,
                namespace=StoreNamespace.SNAPSHOT,
                snapshot_id=snapshot.id,
                key=path,
                hash=digest,
                size=len(data),
            )
        )
    db.commit()
    return snapshot


def add_dirs(db: Session, snapshot_id: uuid.UUID, *paths: str) -> None:
    """Folder entries of a snapshot, as a publish records its empty folders."""
    db.add_all(
        StoreSnapshotEntry(snapshot_id=snapshot_id, path=p, kind=SnapshotEntryKind.DIR)
        for p in paths
    )
    db.commit()
