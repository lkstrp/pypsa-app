"""S3 client for the shared content store bucket.

Blobs sit flat at ``objects/<digest>``. SigV4, path-style addressing.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from pypsa_app.backend.bucket.verify import verify_stream
from pypsa_app.backend.errors import BlobCorruptError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.settings import Settings

logger = logging.getLogger(__name__)

_READ_CHUNK = 1024 * 1024
_DELETE_BATCH = 1000
_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


def _is_missing(exc: ClientError) -> bool:
    return str(exc.response.get("Error", {}).get("Code")) in _NOT_FOUND


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(value)
    return value


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(value)
    return value


def _key(digest: str) -> str:
    return f"objects/{digest}"


def _chunks_key(digest: str) -> str:
    return f"chunks/{digest}"


class BucketUnavailableError(Exception):
    """The bucket could not be reached or refused a write."""


@dataclass(frozen=True)
class ListedObject:
    """One bucket listing entry, ``last_modified`` timezone-aware."""

    key: str
    size: int
    last_modified: datetime


@dataclass(frozen=True)
class Part:
    hash: str
    size: int


@dataclass(frozen=True)
class ChunkList:
    """The parts of a blob stored above the part size, in order."""

    size: int
    part_size: int
    parts: tuple[Part, ...]


class Bucket:
    def __init__(
        self,
        *,
        endpoint: str | None,
        name: str,
        access_key_id: str,
        secret_access_key: str,
        region: str,
        presign_seconds: int,
    ) -> None:
        self.name = name
        self._presign_seconds = presign_seconds
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> Bucket | None:
        if not settings.store_bucket_enabled:
            return None
        name = settings.store_bucket_name
        key = settings.store_bucket_access_key_id
        secret = settings.store_bucket_secret_access_key
        if name is None or key is None or secret is None:
            msg = "store_bucket_enabled without all bucket settings"
            raise RuntimeError(msg)
        return cls(
            endpoint=settings.store_bucket_endpoint,
            name=name,
            access_key_id=key,
            secret_access_key=secret,
            region=settings.store_bucket_region,
            presign_seconds=settings.store_presign_seconds,
        )

    def _head_key(self, key: str) -> int | None:
        try:
            resp = self._client.head_object(Bucket=self.name, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise
        return int(resp["ContentLength"])

    def head(self, digest: str) -> int | None:
        """Size in bytes of the single object ``objects/<digest>``, or None."""
        return self._head_key(_key(digest))

    def head_blob(self, digest: str) -> int | None:
        """Blob size: the single object's, else the size its chunk list records.

        A chunked blob with a part missing or at another size is None.
        """
        size = self.head(digest)
        if size is not None:
            return size
        try:
            chunks = self.chunk_list(digest)
        except BlobCorruptError:
            return None
        if chunks is None:
            return None
        for part in dict.fromkeys(chunks.parts):
            if self.head(part.hash) != part.size:
                return None
        return chunks.size

    def declared_size(self, digest: str) -> int | None:
        """The size the bucket records for ``digest``, complete or not.

        The single object's size, else the size its chunk list records even with
        a part missing; None when neither is there or the list is malformed.
        """
        size = self.head(digest)
        if size is not None:
            return size
        try:
            chunks = self.chunk_list(digest)
        except BlobCorruptError:
            return None
        return chunks.size if chunks is not None else None

    def put_bytes(self, key: str, data: bytes) -> None:
        try:
            self._client.put_object(Bucket=self.name, Key=key, Body=data)
        except (ClientError, BotoCoreError) as exc:
            msg = f"the bucket refused a write to {key}"
            raise BucketUnavailableError(msg) from exc

    def get_bytes(self, key: str) -> bytes | None:
        try:
            resp = self._client.get_object(Bucket=self.name, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise
        body = resp["Body"]
        try:
            return bytes(body.read())
        finally:
            body.close()

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self.name, Prefix=prefix
        )
        for page in pages:
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
        return keys

    def list_objects(self, prefix: str) -> list[ListedObject]:
        """Every object under ``prefix`` with its size and last-modified time."""
        found: list[ListedObject] = []
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self.name, Prefix=prefix
        )
        for page in pages:
            found.extend(
                ListedObject(obj["Key"], int(obj["Size"]), obj["LastModified"])
                for obj in page.get("Contents", [])
            )
        return found

    def delete_keys(self, keys: list[str]) -> None:
        """Delete the objects at ``keys``, missing ones included."""
        try:
            for start in range(0, len(keys), _DELETE_BATCH):
                batch = keys[start : start + _DELETE_BATCH]
                resp = self._client.delete_objects(
                    Bucket=self.name,
                    Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
                )
                # Garage reports a missing key as NoSuchKey even in quiet mode.
                errors = [
                    e for e in resp.get("Errors", []) if e.get("Code") != "NoSuchKey"
                ]
                if errors:
                    msg = f"the bucket refused to delete {errors[0]['Key']}"
                    raise BucketUnavailableError(msg)
        except (ClientError, BotoCoreError) as exc:
            msg = "the bucket refused a delete"
            raise BucketUnavailableError(msg) from exc

    def chunk_list(self, digest: str) -> ChunkList | None:
        raw = self.get_bytes(_chunks_key(digest))
        if raw is None:
            return None
        try:
            doc = json.loads(raw)
            chunks = ChunkList(
                size=_int(doc["size"]),
                part_size=_int(doc["part_size"]),
                parts=tuple(
                    Part(_str(p["hash"]), _int(p["size"])) for p in doc["parts"]
                ),
            )
        except (ValueError, KeyError, TypeError) as exc:
            msg = f"The chunk list of blob {digest} is malformed"
            raise BlobCorruptError(msg, digest) from exc
        if not chunks.parts or sum(p.size for p in chunks.parts) != chunks.size:
            msg = f"The chunk list of blob {digest} does not add up to its size"
            raise BlobCorruptError(msg, digest)
        return chunks

    def chunk_parts(self, digest: str) -> tuple[Part, ...]:
        """Every part ``digest``'s chunk list names, read leniently for GC.

        A list that fails `chunk_list`'s checks still names its parts: an entry
        with a string hash counts, its size 0 when unreadable. Only an absent or
        unparseable list names none.
        """
        raw = self.get_bytes(_chunks_key(digest))
        if raw is None:
            return ()
        try:
            entries = json.loads(raw)["parts"]
            if not isinstance(entries, list):
                raise TypeError(entries)  # noqa: TRY301
        except (ValueError, KeyError, TypeError):
            logger.warning(
                "Chunk list of blob %s is unparseable, treating its parts as absent",
                digest,
            )
            return ()
        parts: list[Part] = []
        for p in entries:
            if not isinstance(p, dict) or not isinstance(p.get("hash"), str):
                continue
            try:
                size = _int(p.get("size"))
            except TypeError:
                size = 0
            parts.append(Part(p["hash"], size))
        return tuple(parts)

    def write_chunk_list(self, digest: str, chunks: ChunkList) -> None:
        doc = {
            "size": chunks.size,
            "part_size": chunks.part_size,
            "parts": [{"hash": p.hash, "size": p.size} for p in chunks.parts],
        }
        self.put_bytes(_chunks_key(digest), json.dumps(doc).encode())

    def iter_blob(self, digest: str) -> Iterator[bytes]:
        """The blob's verified bytes: the single object, else each part in order.

        The last piece is held back until the hash matches, else `BlobCorruptError`
        is raised after deleting the key proven bad.
        """
        yield from self._purging(self._blob_pieces(digest))

    def iter_part(self, part: Part) -> Iterator[bytes]:
        """The bytes of one stored part, checked against its hash and size."""
        yield from self._purging(self._part_pieces(part, part.hash))

    def _blob_pieces(self, digest: str) -> Iterator[bytes]:
        if self.head(digest) is not None:
            yield from verify_stream(
                self._iter_object(_key(digest)),
                expect_hash=digest,
                digest=digest,
                key=_key(digest),
                hold_last=True,
            )
            return
        chunks = self.chunk_list(digest)
        if chunks is None:
            msg = f"blob {digest} is not in the bucket"
            raise FileNotFoundError(msg)
        parts = (
            piece for part in chunks.parts for piece in self._part_pieces(part, digest)
        )
        yield from verify_stream(
            parts,
            expect_hash=digest,
            digest=digest,
            expect_size=chunks.size,
            key=_chunks_key(digest),
            hold_last=True,
        )

    def _part_pieces(self, part: Part, digest: str) -> Iterator[bytes]:
        return verify_stream(
            self._iter_object(_key(part.hash)),
            expect_hash=part.hash,
            digest=digest,
            expect_size=part.size,
            key=_key(part.hash),
        )

    def _purging(self, pieces: Iterator[bytes]) -> Iterator[bytes]:
        try:
            yield from pieces
        except BlobCorruptError as exc:
            if exc.key is not None:
                logger.warning(
                    "Deleting %s: it does not match blob %s", exc.key, exc.digest
                )
                self.delete_keys([exc.key])
            raise

    def _iter_object(self, key: str) -> Iterator[bytes]:
        try:
            body = self._client.get_object(Bucket=self.name, Key=key)["Body"]
        except ClientError as exc:
            if _is_missing(exc):
                msg = f"{key} is not in the bucket"
                raise FileNotFoundError(msg) from exc
            raise
        try:
            yield from body.iter_chunks(_READ_CHUNK)
        finally:
            body.close()

    def _presign(self, op: str, digest: str, **params: object) -> str:
        return str(
            self._client.generate_presigned_url(
                op,
                Params={"Bucket": self.name, "Key": _key(digest), **params},
                ExpiresIn=self._presign_seconds,
            )
        )

    def presign_get(self, digest: str) -> str:
        return self._presign("get_object", digest)

    def presign_put(self, digest: str) -> str:
        """A PUT URL that signs ``x-amz-checksum-sha256`` over ``digest``.

        The checksum is signed as defence only: not every provider enforces it
        (#1257), so a stored body may not hash to ``digest``. Readers must verify,
        and the hub does so through this client's ``iter_blob`` and ``iter_part``.
        """
        checksum = base64.b64encode(bytes.fromhex(digest)).decode()
        return self._presign("put_object", digest, ChecksumSHA256=checksum)

    def download(self, digest: str, dest: Path) -> None:
        """Write the verified blob to `dest`, reassembling a chunked one."""
        with dest.open("wb") as out:
            for piece in self.iter_blob(digest):
                out.write(piece)
