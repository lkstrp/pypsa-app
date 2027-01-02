"""S3 client for the shared content store bucket.

Blobs sit flat at ``objects/<digest>``. SigV4, path-style addressing.
"""

from __future__ import annotations

import base64
import contextlib
import json
from typing import TYPE_CHECKING

from pypsa_app.backend.bucket.types import (
    BucketUnavailableError,
    ChunkList,
    ListedObject,
    Part,
)
from pypsa_app.backend.extras import missing_package

try:
    import boto3
    from boto3.exceptions import Boto3Error
    from boto3.s3.transfer import TransferConfig
    from botocore.client import Config
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError as exc:
    purpose = "The S3 bucket"
    raise missing_package(purpose, "boto3") from exc

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

    from pypsa_app.backend.settings import Settings

_READ_CHUNK = 1024 * 1024
_DELETE_BATCH = 1000
# The most S3 takes in one PUT.
_SINGLE_PUT_LIMIT = 5 * 1024**3
_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


def _is_missing(exc: ClientError) -> bool:
    return str(exc.response.get("Error", {}).get("Code")) in _NOT_FOUND


def _key(digest: str) -> str:
    return f"objects/{digest}"


def _chunks_key(digest: str) -> str:
    return f"chunks/{digest}"


def _checksum(digest: str) -> str:
    """Return the `x-amz-checksum-sha256` value of a hex digest."""
    return base64.b64encode(bytes.fromhex(digest)).decode()


@contextlib.contextmanager
def _translated(failure: str) -> Generator[None]:
    """Raise what S3 raises in the block as BucketUnavailableError(`failure`).

    Catch a missing object inside the block, before it is translated.
    """
    try:
        yield
    except (ClientError, BotoCoreError, Boto3Error) as exc:
        raise BucketUnavailableError(failure) from exc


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
        name = settings.store.bucket_name
        key = settings.store.bucket_access_key_id
        secret = settings.store.bucket_secret_access_key
        if name is None or key is None or secret is None:
            msg = "store_bucket_enabled without all bucket settings"
            raise RuntimeError(msg)
        return cls(
            endpoint=settings.store.bucket_endpoint,
            name=name,
            access_key_id=key,
            secret_access_key=secret,
            region=settings.store.bucket_region,
            presign_seconds=settings.store.presign_seconds,
        )

    def _head_key(self, key: str) -> int | None:
        with _translated(f"the bucket could not head {key}"):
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
        """Blob size: the single object's, else the size its chunk list records."""
        size = self.head(digest)
        if size is not None:
            return size
        chunks = self.chunk_list(digest)
        return None if chunks is None else chunks.size

    def put_bytes(
        self, key: str, data: bytes, *, cache_control: str | None = None
    ) -> None:
        extra = {} if cache_control is None else {"CacheControl": cache_control}
        with _translated(f"the bucket refused a write to {key}"):
            self._client.put_object(Bucket=self.name, Key=key, Body=data, **extra)

    def upload_file(self, key: str, path: Path, sha256: str) -> None:
        """Store the file at `key` with its SHA-256 as the checksum.

        Above `_SINGLE_PUT_LIMIT` the upload is multipart, checksummed by part.
        """
        with _translated(f"the bucket refused a write to {key}"):
            if path.stat().st_size > _SINGLE_PUT_LIMIT:
                self._client.upload_file(
                    str(path),
                    self.name,
                    key,
                    ExtraArgs={"ChecksumAlgorithm": "SHA256"},
                    Config=TransferConfig(multipart_threshold=_SINGLE_PUT_LIMIT),
                )
                return
            with path.open("rb") as body:
                self._client.put_object(
                    Bucket=self.name,
                    Key=key,
                    Body=body,
                    ChecksumAlgorithm="SHA256",
                    ChecksumSHA256=_checksum(sha256),
                )

    def get_bytes(self, key: str) -> bytes | None:
        with _translated(f"the bucket could not read {key}"):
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

    def list_objects(self, prefix: str) -> list[ListedObject]:
        """Every object under ``prefix`` with its size and last-modified time."""
        found: list[ListedObject] = []
        with _translated(f"the bucket could not list {prefix}"):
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
        with _translated("the bucket refused a delete"):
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

    def chunk_list(self, digest: str) -> ChunkList | None:
        raw = self.get_bytes(_chunks_key(digest))
        if raw is None:
            return None
        doc = json.loads(raw)
        return ChunkList(
            size=int(doc["size"]),
            part_size=int(doc["part_size"]),
            parts=tuple(Part(str(p["hash"]), int(p["size"])) for p in doc["parts"]),
        )

    def write_chunk_list(self, digest: str, chunks: ChunkList) -> None:
        doc = {
            "size": chunks.size,
            "part_size": chunks.part_size,
            "parts": [{"hash": p.hash, "size": p.size} for p in chunks.parts],
        }
        self.put_bytes(_chunks_key(digest), json.dumps(doc).encode())

    def iter_blob(self, digest: str) -> Iterator[bytes]:
        """Return the blob's bytes: the single object, else each part in order."""
        if self.head(digest) is not None:
            yield from self._iter_object(_key(digest))
            return
        chunks = self.chunk_list(digest)
        if chunks is None:
            msg = f"blob {digest} is not in the bucket"
            raise FileNotFoundError(msg)
        for part in chunks.parts:
            yield from self._iter_object(_key(part.hash))

    def iter_part(self, part: Part) -> Iterator[bytes]:
        """Return the bytes of one stored part of a chunked blob."""
        yield from self._iter_object(_key(part.hash))

    def _iter_object(self, key: str) -> Iterator[bytes]:
        with _translated(f"the bucket could not read {key}"):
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
        with _translated(f"the bucket could not sign a URL for {_key(digest)}"):
            return str(
                self._client.generate_presigned_url(
                    op,
                    Params={"Bucket": self.name, "Key": _key(digest), **params},
                    ExpiresIn=self._presign_seconds,
                )
            )

    def presign_get(self, digest: str) -> str:
        """Return a GET URL whose response a browser saves instead of rendering."""
        return self._presign(
            "get_object",
            digest,
            ResponseContentType="application/octet-stream",
            ResponseContentDisposition="attachment",
        )

    def presign_put(self, digest: str) -> str:
        """Return a PUT URL that signs ``x-amz-checksum-sha256`` over ``digest``.

        The checksum is signed, but not every provider enforces it (#1257), so a
        stored body may not hash to ``digest``.
        """
        return self._presign("put_object", digest, ChecksumSHA256=_checksum(digest))

    def download(self, digest: str, dest: Path) -> None:
        """Write the blob to `dest`, reassembling a chunked one."""
        if self.head(digest) is not None:
            with _translated(f"the bucket could not read {_key(digest)}"):
                try:
                    self._client.download_file(self.name, _key(digest), str(dest))
                except ClientError as exc:
                    if _is_missing(exc):
                        msg = f"blob {digest} is not in the bucket"
                        raise FileNotFoundError(msg) from exc
                    raise
            return
        with dest.open("wb") as out:
            for piece in self.iter_blob(digest):
                out.write(piece)
