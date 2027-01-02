"""Client for the app's shared store API, standard library only.

Imported by the storage plugin beside `__init__.py`, so it must not import
`pypsa_app` or `runner`.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, BinaryIO

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
TIMEOUT = 30
_CHUNK = 1 << 20


# Longest a store may keep refusing, counted from its first refusal.
PATIENCE = 600.0
# The app's rate limit window is a minute.
MIN_WAIT, MAX_WAIT = 1.0, 60.0
BACKOFF = (1.0, 2.0, 4.0, 8.0, 16.0)


def _retry_after(headers: Any) -> float:
    """Read `Retry-After` in seconds, 0 when the answer names none."""
    try:
        return float(int(str(headers.get("Retry-After", "")).strip()))
    except (AttributeError, ValueError):
        return 0.0


class _PartReader(io.BufferedIOBase):
    """A read-only view of `length` bytes of `f` from its current position."""

    def __init__(self, f: BinaryIO, length: int) -> None:
        self._f = f
        self._length = length
        self._left = length
        # Set when the disk failed, which urllib reports like a network error.
        self.error: OSError | None = None

    def readable(self) -> bool:
        return True

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0 or size > self._left:
            size = self._left
        try:
            data = self._f.read(size)
        except OSError as e:
            self.error = e
            raise
        self._left -= len(data)
        return data

    def seekable(self) -> bool:
        return self._f.seekable()

    def tell(self) -> int:
        return self._length - self._left

    def seek(self, pos: int, whence: int = io.SEEK_SET) -> int:
        if whence != io.SEEK_SET:
            raise io.UnsupportedOperation
        self._f.seek(pos - self.tell(), io.SEEK_CUR)
        self._left = self._length - pos
        return pos


# Cloudflare refuses the default Python-urllib agent (error 1010).
USER_AGENT = "snakemake-storage-plugin-pypsa-app"


class Unreachable(Exception):  # noqa: N818
    """The store did not answer as the contract says."""


class Refused(Exception):  # noqa: N818
    """A healthy store refused this request (a 422), so only this output is skipped."""


class BlobMissing(Exception):  # noqa: N818
    """The store holds no blob for the hash (a 404), which is a miss, not an outage."""


class Refused429(Exception):  # noqa: N818
    """The store asks to come back after `retry_after` seconds."""

    def __init__(self, retry_after: float, error: Exception) -> None:
        super().__init__(retry_after, error)
        self.retry_after = retry_after
        self.error = error


class Broken(Exception):  # noqa: N818
    """The connection or the server failed the call."""

    def __init__(self, error: Exception) -> None:
        super().__init__(error)
        self.error = error


def patiently[T](call: Callable[[], T]) -> T:
    """Make `call` until it returns, or the store has had its chance."""
    backoff = iter(BACKOFF)
    first_refusal = None
    while True:
        try:
            return call()
        except Refused429 as e:
            now = time.monotonic()
            first_refusal = now if first_refusal is None else first_refusal
            if now - first_refusal >= PATIENCE:
                # `from` keeps the request's own exception, which may quote a signed
                # URL, out of the traceback.
                raise e.error from e.error.__cause__
            time.sleep(min(max(e.retry_after, MIN_WAIT), MAX_WAIT))
        except Broken as e:
            wait = next(backoff, None)
            if wait is None:
                raise e.error from e.error.__cause__
            time.sleep(wait)


@dataclass(frozen=True)
class Entry:
    path: str
    hash: str
    size: int


def _hostname(host: str) -> str:
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def base_url(host: str) -> str:
    scheme = "http" if _hostname(host) in LOOPBACK_HOSTS else "https"
    return f"{scheme}://{host}/api/v1/store"


def _public(url: str) -> str:
    """Drop the query of `url`, which holds a presigned signature."""
    return url.partition("?")[0]


def _failure(method: str, url: str, e: Exception) -> tuple[str, Exception | None]:
    """Give the error text and cause for a request that got no answer.

    An `HTTPException` may quote the URL with its query, so only its type is kept.
    """
    if isinstance(e, http.client.HTTPException):
        return f"{method} {_public(url)}: {type(e).__name__}", None
    return f"{method} {_public(url)}: {e}", e


def _status_error(status: int, headers: Any, error: Exception) -> Exception:
    """Give what to raise for a refused call, by whether it is worth another try."""
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return Refused429(_retry_after(headers), error)
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return Broken(error)
    return error


def _broken(method: str, url: str, e: Exception) -> Broken:
    msg, cause = _failure(method, url, e)
    error = Unreachable(msg)
    error.__cause__ = cause
    return Broken(error)


class _Response:
    def __init__(self, status: int, body: bytes, headers: Any) -> None:
        self.status = status
        self.body = body
        self.headers = headers

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as e:
            msg = "the store answered with invalid JSON"
            raise Unreachable(msg) from e


class StoreClient:
    def __init__(self, host: str, token: str | None) -> None:
        self.host = host
        self.token = token
        self.base = base_url(host)

    def _request(
        self,
        method: str,
        url: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
        auth: bool = False,
        expected: tuple[int, ...] = (200,),
    ) -> _Response:
        """Send `body` as JSON, or as is when it is bytes or a binary file."""
        headers = {"User-Agent": USER_AGENT, **(headers or {})}
        data = None
        if body is not None:
            if isinstance(body, (bytes, io.BufferedIOBase)):
                data = body
            else:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310
        stream = data if isinstance(data, io.BufferedIOBase) else None
        start = stream.tell() if stream else 0

        def send() -> _Response:
            if stream:
                stream.seek(start)
            try:
                try:
                    with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:  # noqa: S310
                        status, payload, hdrs = resp.status, resp.read(), resp.headers
                except urllib.error.HTTPError as e:
                    status, payload, hdrs = e.code, e.read(), e.headers
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                if isinstance(data, _PartReader) and data.error is not None:
                    raise data.error from e
                raise _broken(method, url, e) from e
            if status in expected:
                return _Response(status, payload, hdrs)
            if status == HTTPStatus.UNPROCESSABLE_ENTITY:
                msg = f"{method} {_public(url)}: refused with status {status}"
                raise Refused(msg)
            msg = f"{method} {_public(url)}: unexpected status {status}"
            raise _status_error(status, hdrs, Unreachable(msg))

        return patiently(send)

    def lookup(self, name: str) -> list[Entry] | None:
        resp = self._request(
            "GET",
            f"{self.base}/pointers/{name}",
            expected=(HTTPStatus.OK, HTTPStatus.NOT_FOUND),
        )
        if resp.status == HTTPStatus.NOT_FOUND:
            return None
        try:
            return [
                Entry(f["path"], f["hash"], int(f["size"]))
                for f in resp.json()["files"]
            ]
        except (KeyError, TypeError, ValueError) as e:
            msg = f"malformed pointer for {name}"
            raise Unreachable(msg) from e

    def fetch(self, digest: str, dest: Path) -> None:
        """Download the blob `digest` to `dest`, sending no credential.

        Network failures raise `Unreachable`, local file errors stay `OSError`.
        """
        patiently(lambda: self._download(digest, dest))

    def _download(self, digest: str, dest: Path) -> None:
        """Ask for the blob once, which signs a fresh link, and write it whole."""
        url = f"objects/{digest}"
        request = urllib.request.Request(  # noqa: S310
            f"{self.base}/{url}", headers={"User-Agent": USER_AGENT}
        )
        network = (urllib.error.URLError, OSError, http.client.HTTPException)
        try:
            resp = urllib.request.urlopen(request, timeout=TIMEOUT)  # noqa: S310
        except urllib.error.HTTPError as e:
            if e.code == HTTPStatus.NOT_FOUND:
                msg = f"GET {url}: not found"
                raise BlobMissing(msg) from e
            msg = f"GET {url}: unexpected status {e.code}"
            error = Unreachable(msg)
            error.__cause__ = e
            raise _status_error(e.code, e.headers, error) from e
        except network as e:
            raise _broken(request.get_method(), url, e) from e
        received = 0
        with resp as body, dest.open("wb") as out:
            length = body.headers.get("Content-Length")
            while True:
                try:
                    chunk = body.read(_CHUNK)
                except network as e:
                    raise _broken(request.get_method(), url, e) from e
                if not chunk:
                    break
                out.write(chunk)
                received += len(chunk)
        # `read(n)` returns short without raising when the connection drops.
        if length is not None and received < int(length):
            msg = f"GET {url}: got {received} of {length} bytes"
            raise Broken(Unreachable(msg))

    def upload(self, digest: str, size: int, source: Path) -> None:
        resp = self._request(
            "POST",
            f"{self.base}/uploads",
            body={"hash": digest, "size": size},
            auth=True,
        ).json()
        if not isinstance(resp, dict):
            msg = "malformed upload response"
            raise Unreachable(msg)
        state = resp.get("state")
        if state == "present":
            return
        if state == "single":
            url = resp.get("url")
            if not isinstance(url, str):
                msg = "malformed upload response"
                raise Unreachable(msg)
            with source.open("rb") as f:
                self._put(url, digest, size, _PartReader(f, size))
            self._complete({"hash": digest, "size": size})
            return
        if state != "chunked":
            msg = f"unexpected upload state {state!r}"
            raise Unreachable(msg)
        part_size = resp.get("part_size")
        if (
            not isinstance(part_size, int)
            or isinstance(part_size, bool)
            or part_size <= 0
        ):
            msg = "malformed upload response"
            raise Unreachable(msg)
        self._upload_parts(digest, size, source, part_size)

    def _upload_parts(
        self, digest: str, size: int, source: Path, part_size: int
    ) -> None:
        """Hash `source` in parts, PUT the ones the bucket lacks, then complete."""
        parts: list[tuple[str, int]] = []
        with source.open("rb") as f:
            while True:
                h = hashlib.sha256()
                n = 0
                while n < part_size and (chunk := f.read(min(_CHUNK, part_size - n))):
                    h.update(chunk)
                    n += len(chunk)
                if n == 0:
                    break
                parts.append((h.hexdigest(), n))
        hashes = [h for h, _n in parts]
        urls = self._request(
            "POST",
            f"{self.base}/uploads/parts",
            body={"hash": digest, "size": size, "parts": hashes},
            auth=True,
        ).json()
        urls = urls.get("urls") if isinstance(urls, dict) else None
        if not isinstance(urls, list) or len(urls) != len(parts):
            msg = "malformed upload response"
            raise Unreachable(msg)
        with source.open("rb") as f:
            for (part_hash, part_len), url in zip(parts, urls, strict=True):
                if url is None:
                    f.seek(part_len, io.SEEK_CUR)
                    continue
                if not isinstance(url, str):
                    msg = "malformed upload response"
                    raise Unreachable(msg)
                self._put(url, part_hash, part_len, _PartReader(f, part_len))
        self._complete({"hash": digest, "size": size, "parts": hashes})

    def _complete(self, body: dict[str, Any]) -> None:
        self._request("POST", f"{self.base}/uploads/complete", body=body, auth=True)

    def _put(
        self,
        url: str,
        digest: str,
        size: int,
        body: bytes | BinaryIO | io.BufferedIOBase,
    ) -> None:
        """PUT `body` to a presigned URL.

        The URL refuses a body not hashing to `digest`.
        """
        checksum = base64.b64encode(bytes.fromhex(digest)).decode()
        headers = {
            "Content-Length": str(size),
            "x-amz-checksum-sha256": checksum,
        }
        try:
            self._request("PUT", url, body=body, headers=headers)
        except Refused as e:
            # A 422 is the store API's refusal, from the bucket it is an outage.
            raise Unreachable(str(e)) from e

    def write_pointer(self, name: str, entries: list[Entry]) -> bool:
        resp = self._request(
            "PUT",
            f"{self.base}/pointers/{name}",
            body={
                "files": [
                    {"path": e.path, "hash": e.hash, "size": e.size} for e in entries
                ]
            },
            auth=True,
            expected=(HTTPStatus.OK, HTTPStatus.CONFLICT),
        )
        if resp.status == HTTPStatus.CONFLICT:
            return False
        return bool(resp.json().get("written"))
