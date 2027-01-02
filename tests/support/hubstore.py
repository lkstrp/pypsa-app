"""A store bucket behind the hub's store, for the publishing site's tests."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import StorePendingUpload
from pypsa_app.backend.services.store.snapshots import read_snapshot
from tests.support import s3
from tests.support.settings import settings_override

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket
    from pypsa_app.backend.schemas.store import SnapshotFile


def hub_bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    """A store bucket every module that asks for the process bucket gets, in server
    mode, which is where a hub with a bucket runs."""
    settings_override(mode="server")
    with s3.store_bucket() as client:
        bucket_client.install(client)
        if not s3.is_real():
            # Presigned URLs are PUT over urllib, which moto does not intercept.
            monkeypatch.setattr(
                sys.modules["runner.plugin.pypsa_app_snapshot._publish"],
                "put_part",
                put_part_into(client),
            )
        yield client


@pytest.fixture
def private_bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The store bucket an attach on a server writes to."""
    for _ in hub_bucket(monkeypatch):
        yield


def put_part_into(bucket: Bucket) -> Callable[..., None]:
    """A `put_part` that writes the part into `bucket` instead of over urllib."""

    def put_part(
        url: str,
        path: Path,
        offset: int,
        length: int,
        digest: str,
        *,
        retry: bool = False,
    ) -> None:
        del url, retry
        with path.open("rb") as f:
            f.seek(offset)
            bucket.put_bytes(f"objects/{digest}", f.read(length))

    return put_part


def current_files(db: Session, project_id: uuid.UUID) -> dict[str, SnapshotFile]:
    """Return the files of the current snapshot by path, empty before the first."""
    try:
        files = read_snapshot(db, project_id, None).files
    except NotFoundError:
        return {}
    return {f.path: f for f in files}


def pending(db: Session) -> set[tuple[str, uuid.UUID]]:
    """The (digest, run) of every pending upload row, read fresh from the database."""
    db.expire_all()
    return {(p.digest, p.run_id) for p in db.scalars(select(StorePendingUpload))}
