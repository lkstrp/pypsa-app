"""The store contract of the snapshot library and its HTTP implementation.

Standard library only, like the storage plugin's client it mirrors.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import io
import json
import re
import threading
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Protocol

from ._patience import Broken, Refused429, once, patiently
from ._rules import beneath_link, is_hash, link_destination, link_inside

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
TIMEOUT = 30
# The app holds the project lock while it merges a large tree.
PUBLISH_TIMEOUT = 300
_CHUNK = 1 << 20
# Cloudflare refuses the default Python-urllib agent (error 1010).
USER_AGENT = "pypsa-app-snapshot"


_GIT_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _check_path(path: object) -> str:
    parts = path.split("/") if isinstance(path, str) else []
    if (
        not isinstance(path, str)
        or not parts
        or path.startswith("/")
        or any(p in ("", ".", "..") for p in parts)
        or "\0" in path
        or "\\" in path
    ):
        msg = f"unsafe path in snapshot: {path!r}"
        raise ValueError(msg)
    return path


def _row(f: dict[str, Any]) -> FileRow:
    """Parse a snapshot row from the server, refusing paths that leave the workdir."""
    path, digest, mode = _check_path(f["path"]), f["hash"], f.get("mode")
    if not is_hash(digest):
        msg = f"bad hash in snapshot for {path!r}"
        raise ValueError(msg)
    return FileRow(
        path,
        digest,
        int(f["size"]),
        f.get("mtime_ns"),
        None if mode is None else int(mode) & 0o777,
        bool(f["tracked"]),
    )


def _git_sha(sha: object) -> str | None:
    if sha is not None and not (isinstance(sha, str) and _GIT_SHA.fullmatch(sha)):
        msg = f"bad commit id in snapshot: {sha!r}"
        raise ValueError(msg)
    return sha


def _tracked_links(links: object) -> dict[str, str]:
    """Parse the tracked symlinks, refusing any that could write outside its path."""
    if not isinstance(links, dict):
        msg = "tracked_links is not an object"
        raise TypeError(msg)
    for path, target in links.items():
        _check_path(path)
        if (
            not isinstance(target, str)
            or not link_inside(path, target)
            or beneath_link(path, links)
        ):
            msg = f"unsafe tracked link in snapshot for {path!r}: {target!r}"
            raise ValueError(msg)
    return links


def _entry_row(e: dict[str, Any]) -> EntryRow:
    """Parse a folder or link row from the server.

    A link that leaves the workdir is refused.
    """
    path, kind, target, mode = (
        _check_path(e["path"]),
        e["kind"],
        e.get("target"),
        e.get("mode"),
    )
    if kind == "link":
        if not isinstance(target, str) or link_destination(path, target) is None:
            msg = f"unsafe link target in snapshot for {path!r}: {target!r}"
            raise ValueError(msg)
    elif kind != "dir" or target is not None:
        msg = f"bad entry in snapshot for {path!r}"
        raise ValueError(msg)
    return EntryRow(
        path,
        kind,
        target,
        e.get("mtime_ns"),
        None if mode is None else int(mode) & 0o777,
    )


class StoreError(Exception):
    """The store did not answer as the contract says."""


class BlobMissing(StoreError):  # noqa: N818
    """The store holds no blob for the hash."""


@dataclass(frozen=True)
class FileRow:
    path: str
    hash: str
    size: int
    mtime_ns: int | None
    mode: int | None
    tracked: bool = False


@dataclass(frozen=True)
class EntryRow:
    """An empty folder, or a symlink with its target relative to its directory."""

    path: str
    kind: Literal["dir", "link"]
    target: str | None
    mtime_ns: int | None
    mode: int | None


@dataclass(frozen=True)
class Header:
    version: int | None
    base_version: int
    bundle_hash: str | None = None
    refs_digest: str | None = None
    origin_url: str | None = None
    pinned_ref: str | None = None
    git_sha: str | None = None
    tracked_links: dict[str, str] = field(default_factory=dict)
    run_id: str | None = None
    cause: str = "write"
    # Set by the hub only, never sent in a publish.
    base_bundle_hash: str | None = None


@dataclass(frozen=True)
class Snapshot:
    header: Header
    files: list[FileRow]
    entries: list[EntryRow] = field(default_factory=list)


@dataclass(frozen=True)
class Published:
    """The store's answer to a publish.

    It carries the paths where it kept the proposal over a hub change.
    """

    version: int
    written: bool
    merged: bool
    conflicts: list[str]


@dataclass(frozen=True)
class Upload:
    state: Literal["present", "single", "chunked"]
    url: str | None = None
    part_size: int | None = None


class BlobReader(Protocol):
    def fetch(self, digest: str, dest: Path) -> None: ...


class SnapshotStore(Protocol):
    def fetch_to_tier(self, tier: Path, digest: str, size: int | None) -> None:
        """Land the blob in the tier, verified whole and stamped `OLD_MTIME_NS`."""
        ...

    def request_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        *,
        source: Path | None = None,
    ) -> Upload: ...
    def request_parts(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str],
    ) -> list[str | None]: ...
    def complete_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str] | None,
    ) -> None: ...
    def publish(
        self,
        header: Header,
        files: list[FileRow],
        entries: list[EntryRow],
        *,
        held: Sequence[str] = (),
    ) -> Published: ...
    def snapshot(self, version: int | None) -> Snapshot | None: ...


def parse_snapshot(resp: dict[str, Any]) -> Snapshot:
    """Parse a snapshot from the JSON of `GET /projects/{id}/snapshots/{which}`."""
    try:
        header = Header(
            version=int(resp["version"]),
            base_version=int(resp["base_version"]),
            bundle_hash=resp.get("bundle_hash"),
            refs_digest=resp.get("refs_digest"),
            origin_url=resp.get("origin_url"),
            pinned_ref=resp.get("pinned_ref"),
            git_sha=_git_sha(resp["git_sha"]),
            tracked_links=_tracked_links(resp["tracked_links"]),
            run_id=resp.get("run_id"),
            cause=resp["cause"],
            base_bundle_hash=resp.get("base_bundle_hash"),
        )
        files = [_row(f) for f in resp["files"]]
        entries = [_entry_row(e) for e in resp.get("entries") or []]
    except (KeyError, TypeError, ValueError) as e:
        msg = "malformed snapshot response"
        raise StoreError(msg) from e
    return Snapshot(header, files, entries)


class _PartReader(io.BufferedIOBase):
    """A read-only view of `length` bytes of `f` from its current position."""

    def __init__(self, f: BinaryIO, length: int) -> None:
        self._f = f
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


def _status_error(status: int, headers: Any, error: StoreError) -> Exception:
    """Give what to raise for a refused call, by whether it is worth another try."""
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return Refused429(_retry_after(headers), error)
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return Broken(error)
    return error


def _broken(method: str, url: str, e: Exception) -> Broken:
    msg, cause = _failure(method, url, e)
    error = StoreError(msg)
    error.__cause__ = cause
    return Broken(error)


def _retry_after(headers: Any) -> float:
    """Read `Retry-After` in seconds, 0 when the answer names none."""
    try:
        return float(int(str(headers.get("Retry-After", "")).strip()))
    except (AttributeError, ValueError):
        return 0.0


def put_part(
    url: str,
    path: Path,
    offset: int,
    length: int,
    digest: str,
    *,
    retry: bool = False,
) -> None:
    """PUT `length` bytes of `path` from `offset` to a presigned URL.

    The URL refuses a body not hashing to `digest`.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Content-Length": str(length),
        "x-amz-checksum-sha256": base64.b64encode(bytes.fromhex(digest)).decode(),
    }

    def send() -> None:
        with path.open("rb") as f:
            f.seek(offset)
            body = _PartReader(f, length)
            request = urllib.request.Request(  # noqa: S310
                url, data=body, method="PUT", headers=headers
            )
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT):  # noqa: S310
                    pass
            except urllib.error.HTTPError as e:
                msg = f"PUT {_public(url)}: unexpected status {e.code}"
                error = StoreError(msg)
                error.__cause__ = e
                raise _status_error(e.code, e.headers, error) from e
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                if body.error is not None:
                    msg = f"PUT {_public(url)}: cannot read {path}: {body.error}"
                    raise StoreError(msg) from body.error
                raise _broken(request.get_method(), url, e) from e

    (patiently if retry else once)(send)


def part_hashes(path: Path, part_size: int) -> list[tuple[str, int]]:
    """Return the sha256 and length of each `part_size` part of `path`.

    It runs in bounded memory.
    """
    parts: list[tuple[str, int]] = []
    with path.open("rb") as f:
        while True:
            h = hashlib.sha256()
            n = 0
            while n < part_size and (chunk := f.read(min(_CHUNK, part_size - n))):
                h.update(chunk)
                n += len(chunk)
            if n == 0:
                return parts
            parts.append((h.hexdigest(), n))


def _hostname(host: str) -> str:
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def base_url(host: str) -> str:
    scheme = "http" if _hostname(host) in LOOPBACK_HOSTS else "https"
    return f"{scheme}://{host}/api/v1/store"


class HttpStore:
    """The store routes of the app, authorised by a run token or a session token."""

    def __init__(self, host: str, token: str, project_id: str) -> None:
        self.token = token
        self.project_id = project_id
        self.base = base_url(host)
        # The app joins one large file of a project at a time and refuses the rest.
        self._join = threading.Lock()

    def _request(
        self,
        method: str,
        url: str,
        body: Any = None,
        expected: tuple[int, ...] = (HTTPStatus.OK,),
        *,
        auth: bool = True,
        timeout: float = TIMEOUT,
    ) -> tuple[int, bytes]:
        headers = {"User-Agent": USER_AGENT}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310

        def send() -> tuple[int, bytes]:
            hdrs = None
            try:
                try:
                    with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310
                        status, payload = resp.status, resp.read()
                except urllib.error.HTTPError as e:
                    status, payload, hdrs = e.code, e.read(), e.headers
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                raise _broken(method, url, e) from e
            if status not in expected:
                msg = f"{method} {_public(url)}: unexpected status {status}"
                raise _status_error(status, hdrs, StoreError(msg))
            return status, payload

        return patiently(send)

    def _json(self, payload: bytes) -> dict[str, Any]:
        try:
            out = json.loads(payload)
        except ValueError as e:
            msg = "the store answered with invalid JSON"
            raise StoreError(msg) from e
        if not isinstance(out, dict):
            msg = "malformed store response"
            raise StoreError(msg)
        return out

    def request_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        *,
        source: Path | None = None,  # noqa: ARG002
    ) -> Upload:
        _, payload = self._request(
            "POST",
            f"{self.base}/uploads",
            {"hash": hash, "size": size},
        )
        resp = self._json(payload)
        state, url, part_size = (
            resp.get("state"),
            resp.get("url"),
            resp.get("part_size"),
        )
        if state == "present":
            return Upload("present")
        if state == "single" and isinstance(url, str):
            return Upload("single", url=url)
        if (
            state == "chunked"
            and isinstance(part_size, int)
            and not isinstance(part_size, bool)
            and part_size > 0
        ):
            return Upload("chunked", part_size=part_size)
        msg = f"malformed upload response {resp!r}"
        raise StoreError(msg)

    def request_parts(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str],
    ) -> list[str | None]:
        _, payload = self._request(
            "POST",
            f"{self.base}/uploads/parts",
            {"hash": hash, "size": size, "parts": parts},
        )
        urls = self._json(payload).get("urls")
        if (
            not isinstance(urls, list)
            or len(urls) != len(parts)
            or any(u is not None and not isinstance(u, str) for u in urls)
        ):
            msg = "malformed upload response"
            raise StoreError(msg)
        return urls

    def complete_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str] | None,
    ) -> None:
        body: dict[str, Any] = {"hash": hash, "size": size}
        if parts is not None:
            body["parts"] = parts
        with contextlib.nullcontext() if parts is None else self._join:
            self._request("POST", f"{self.base}/uploads/complete", body)

    def publish(
        self,
        header: Header,
        files: list[FileRow],
        entries: list[EntryRow],
        *,
        held: Sequence[str] = (),
    ) -> Published:
        """Propose ``files`` and ``entries`` from ``header.base_version``.

        Return the hub's merge. The hub keeps its rows at and under the ``held``
        paths.
        """
        body: dict[str, Any] = {
            **{
                k: v
                for k, v in asdict(header).items()
                if k not in ("version", "base_bundle_hash")
            },
            "files": [asdict(f) for f in files],
            "entries": [asdict(e) for e in entries],
        }
        if held:
            body["held"] = list(held)
        _status, payload = self._request(
            "POST",
            f"{self.base}/projects/{self.project_id}/snapshots",
            body,
            timeout=PUBLISH_TIMEOUT,
        )
        resp = self._json(payload)
        try:
            return Published(
                int(resp["version"]),
                bool(resp["written"]),
                bool(resp["merged"]),
                [str(p) for p in resp.get("conflicts", [])],
            )
        except (KeyError, TypeError, ValueError) as e:
            msg = "malformed publish response"
            raise StoreError(msg) from e

    def snapshot(self, version: int | None) -> Snapshot | None:
        which = "current" if version is None else str(version)
        status, payload = self._request(
            "GET",
            f"{self.base}/projects/{self.project_id}/snapshots/{which}",
            expected=(HTTPStatus.OK, HTTPStatus.NOT_FOUND),
        )
        if status == HTTPStatus.NOT_FOUND:
            return None
        return parse_snapshot(self._json(payload))

    def fetch_to_tier(self, tier: Path, digest: str, size: int | None) -> None:
        # Imported here, as `_materialise` and its `_walk` import this module.
        from ._materialise import fetch_blob  # noqa: PLC0415

        fetch_blob(self, tier, digest, size)

    def fetch(self, digest: str, dest: Path) -> None:
        """Download the blob `digest` to `dest`, sending no credential."""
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
            msg = f"GET {url}: status {e.code}"
            kind = BlobMissing if e.code == HTTPStatus.NOT_FOUND else StoreError
            error = kind(msg)
            error.__cause__ = e
            raise _status_error(e.code, e.headers, error) from e
        except network as e:
            raise _broken(request.get_method(), url, e) from e
        received = 0
        try:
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
        except OSError as e:
            msg = f"GET {url}: cannot write {dest}: {e}"
            raise StoreError(msg) from e
        # `read(n)` returns short without raising when the connection drops.
        if length is not None and received < int(length):
            msg = f"GET {url}: got {received} of {length} bytes"
            raise Broken(StoreError(msg))
