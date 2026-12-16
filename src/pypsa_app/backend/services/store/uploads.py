"""Upload negotiation: presigned PUTs bound to the claimed sha256.

A blob up to the part size is one object. A larger one is uploaded as parts
of exactly the part size (the last may be shorter), then named by a chunk list
once the joined parts hash to the blob's sha256.
"""

import uuid
from collections.abc import Iterator

from sqlalchemy.orm import Session

from pypsa_app.backend.bucket import require_bucket
from pypsa_app.backend.bucket.client import Bucket, ChunkList, Part
from pypsa_app.backend.bucket.verify import sha256_of
from pypsa_app.backend.errors import (
    BlobCorruptError,
    UnprocessableError,
    UploadPartCorruptError,
)
from pypsa_app.backend.schemas.store import (
    UploadChunked,
    UploadComplete,
    UploadParts,
    UploadPartUrls,
    UploadPresent,
    UploadRequest,
    UploadSingle,
)
from pypsa_app.backend.services.store.pending import record_pending
from pypsa_app.backend.services.store.pointers import is_published
from pypsa_app.backend.settings import settings

_PUBLISHED = "a public pointer names this object at another size"


def _part_count(size: int, part_size: int) -> int:
    return -(-size // part_size)


def _joined_digest(bucket: Bucket, digest: str, parts: list[Part]) -> str:
    """The sha256 of the joined parts, each checked against its own hash."""

    def pieces() -> Iterator[bytes]:
        for i, part in enumerate(parts):
            try:
                yield from bucket.iter_part(part)
            except FileNotFoundError as exc:
                msg = f"part {i} left the bucket during completion"
                raise UnprocessableError(msg) from exc
            except BlobCorruptError as exc:
                msg = f"part {i} does not hash to its name and was deleted"
                raise UploadPartCorruptError(msg, digest, i) from exc

    return sha256_of(pieces())


def _check_part_layout(size: int, hashes: list[str]) -> None:
    part_size = settings.store_part_size
    if size <= part_size:
        msg = "a blob of at most one part is uploaded as a single object"
        raise UnprocessableError(msg)
    if len(hashes) != _part_count(size, part_size):
        msg = "the part count does not match the size and the part size"
        raise UnprocessableError(msg)


def request_upload(
    db: Session, req: UploadRequest, run_id: uuid.UUID | None = None
) -> UploadPresent | UploadSingle | UploadChunked:
    """How the caller should get this blob into the bucket."""
    bucket = require_bucket()
    stored = bucket.head_blob(req.hash)
    if stored == req.size:
        if run_id is None:
            return UploadPresent()
        # Keeps a blob nothing names yet from the collector until the commit.
        if not record_pending(db, bucket, [req.hash], run_id, check=[req.hash]):
            return UploadPresent()
        stored = None
    # A published digest keeps its size even while a part of it is missing.
    if stored != req.size and is_published(db, req.hash):
        declared = stored if stored is not None else bucket.declared_size(req.hash)
        if declared not in (None, req.size):
            raise UnprocessableError(_PUBLISHED)
    part_size = settings.store_part_size
    if req.size > part_size:
        return UploadChunked(part_size=part_size)
    url = bucket.presign_put(req.hash)
    if run_id is not None:
        record_pending(db, bucket, [req.hash], run_id)
    return UploadSingle(url=url)


def request_part_urls(
    db: Session, req: UploadParts, run_id: uuid.UUID | None = None
) -> UploadPartUrls:
    """A presigned PUT for each part the bucket does not hold yet.

    A run caller gets a pending row for the blob and each part, signed or present.
    """
    bucket = require_bucket()
    _check_part_layout(req.size, req.parts)
    if run_id is not None:
        gone = record_pending(
            db, bucket, [req.hash, *req.parts], run_id, check=req.parts, objects=True
        )
    else:
        gone = {h for h in req.parts if bucket.head(h) is None}
    urls = [bucket.presign_put(h) if h in gone else None for h in req.parts]
    return UploadPartUrls(urls=urls)


def complete_upload(db: Session, req: UploadComplete) -> UploadPresent:
    """Verify the uploaded object's size, or the parts of a chunked blob."""
    if req.parts is not None:
        return _complete_chunked(db, req.hash, req.size, req.parts)
    bucket = require_bucket()
    if bucket.head_blob(req.hash) != req.size:
        msg = "the uploaded object does not have the declared size"
        raise UnprocessableError(msg)
    return UploadPresent()


def _complete_chunked(
    db: Session, digest: str, size: int, hashes: list[str]
) -> UploadPresent:
    bucket = require_bucket()
    part_size = settings.store_part_size
    _check_part_layout(size, hashes)
    # Identical chunks repeat a hash: head each distinct part once.
    heads: dict[str, int | None] = {}
    parts: list[Part] = []
    for i, h in enumerate(hashes):
        if h not in heads:
            heads[h] = bucket.head(h)
        stored = heads[h]
        last = i == len(hashes) - 1
        if stored is None:
            msg = f"part {i} is not in the bucket"
            raise UnprocessableError(msg)
        if stored != part_size and not last:
            msg = f"part {i} is not a full part"
            raise UnprocessableError(msg)
        parts.append(Part(h, stored))
    if sum(p.size for p in parts) != size:
        msg = "the parts do not add up to the declared size"
        raise UnprocessableError(msg)
    existing = bucket.head_blob(digest)
    if existing == size:
        return UploadPresent()
    if existing is not None and is_published(db, digest):
        raise UnprocessableError(_PUBLISHED)
    if _joined_digest(bucket, digest, parts) != digest:
        msg = "the parts do not hash to the declared sha256"
        raise UnprocessableError(msg)
    bucket.write_chunk_list(digest, ChunkList(size, part_size, tuple(parts)))
    return UploadPresent()
