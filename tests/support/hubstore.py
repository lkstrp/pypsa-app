"""A store bucket behind the hub's store, for the publishing site's tests."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import StorePendingUpload
from tests.support import s3
from tests.support.settings import settings_override

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Iterator
    from pathlib import Path

    import pytest
    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

_BUCKET_USERS = (
    "pypsa_app.backend.services.projects.file_links",
    "pypsa_app.backend.services.projects.workdir",
    "pypsa_app.backend.services.store.access",
    "pypsa_app.backend.services.store.tier",
    "pypsa_app.backend.services.projects.publish",
    "pypsa_app.backend.workdir.paths",
    "pypsa_app.worker.store_gc",
)


def hub_bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    """A store bucket every module that asks for the process bucket gets, in server
    mode, which is where a hub with a bucket runs."""
    settings_override(mode="server")
    with s3.store_bucket() as client:
        for module in _BUCKET_USERS:
            monkeypatch.setattr(f"{module}.bucket", lambda: client)
        if not s3.is_real():
            # Presigned URLs are PUT over urllib, which moto does not intercept.
            monkeypatch.setattr(
                sys.modules["runner.plugin.pypsa_app_snapshot.publish"],
                "put_part",
                put_part_into(client),
            )
        yield client


def put_part_into(bucket: Bucket) -> Callable[..., None]:
    """A `put_part` that writes the part into `bucket` instead of over urllib."""

    def put_part(url: str, path: Path, offset: int, length: int, digest: str) -> None:
        del url
        with path.open("rb") as f:
            f.seek(offset)
            bucket.put_bytes(f"objects/{digest}", f.read(length))

    return put_part


def pending(db: Session) -> set[tuple[str, uuid.UUID]]:
    """The (digest, run) of every pending upload row, read fresh from the database."""
    db.expire_all()
    return {(p.digest, p.run_id) for p in db.scalars(select(StorePendingUpload))}
