"""Mint file links through the api and follow them into the file host."""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from starlette.testclient import TestClient

from pypsa_app.backend.filehost.app import create_file_host_app
from pypsa_app.backend.models import (
    SnapshotCause,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreTier,
)
from pypsa_app.backend.settings import current
from pypsa_app.backend.workdir.paths import content_store

if TYPE_CHECKING:
    from fastapi import FastAPI
    from httpx2 import Response
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run


def post_links(
    app: FastAPI, project: Project, *items: dict[str, Any]
) -> list[dict[str, Any]]:
    """The batch endpoint's items for `items` (each `{path, at?, as?}`)."""
    res = TestClient(app).post(
        f"/projects/{project.id}/files/links", json={"items": list(items)}
    )
    assert res.status_code == 200, res.text
    out: list[dict[str, Any]] = res.json()["items"]
    return out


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
