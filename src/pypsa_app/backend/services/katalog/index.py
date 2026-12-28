"""The Katalog's index: fetched over its public address, the last good copy on disk.

Freshness and the spacing of retries are file times, so no process holds state.
"""

import hashlib
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import httpx

from pypsa_app.backend.schemas.katalog import KatalogIndex, parse_index
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 600
RETRY_SECONDS = 60
_TIMEOUT_SECONDS = 10.0
_MAX_BYTES = 8 * 1024 * 1024
_USER_AGENT = "pypsa-app"


class IndexState(StrEnum):
    OFF = "off"
    FRESH = "fresh"
    STALE = "stale"
    MISSING = "missing"


@dataclass(frozen=True)
class IndexView:
    """The index as it can be read now.

    `note` is one sentence for the user, None when fresh.
    """

    state: IndexState
    index: KatalogIndex | None
    fetched_at: datetime | None
    note: str | None


@dataclass(frozen=True)
class _Copy:
    index: KatalogIndex
    fetched_at: float


def read_index() -> IndexView:
    """Return the index, fetching it first when due.

    A Katalog that fails to answer keeps the last good copy.
    """
    url = settings.katalog.url
    if not url:
        note = "the Katalog is turned off on this instance"
        return IndexView(IndexState.OFF, None, None, note)
    path = _copy_path(url)
    copy = _load(path)
    failed = path.with_name("failed")
    if _older(copy.fetched_at if copy else None, REFRESH_SECONDS) and _older(
        _mtime(failed), RETRY_SECONDS
    ):
        try:
            index = _fetch(url, path)
        except Exception:
            logger.warning(
                "Could not read the Katalog index",
                extra={"katalog_url": url},
                exc_info=True,
            )
            failed.parent.mkdir(parents=True, exist_ok=True)
            failed.touch()
        else:
            return IndexView(IndexState.FRESH, index, _date(path.stat().st_mtime), None)
    if copy is None:
        note = "the Katalog could not be read yet and no earlier list is stored"
        return IndexView(IndexState.MISSING, None, None, note)
    fetched_at = _date(copy.fetched_at)
    if not _older(copy.fetched_at, REFRESH_SECONDS):
        return IndexView(IndexState.FRESH, copy.index, fetched_at, None)
    note = f"the Katalog could not be updated, this list is from {fetched_at:%Y-%m-%d}"
    return IndexView(IndexState.STALE, copy.index, fetched_at, note)


def current_index() -> KatalogIndex | None:
    """Return the last good copy without fetching."""
    url = settings.katalog.url
    copy = _load(_copy_path(url)) if url else None
    return copy.index if copy else None


def object_url(sha256: str) -> str:
    return f"{settings.katalog.url}/objects/{sha256}"


def _copy_path(url: str) -> Path:
    """One directory per address, so another one never shows this one's runs."""
    digest = hashlib.sha256(url.encode()).hexdigest()[:16]
    return settings.data_dir_path / "katalog" / digest / "index.json"


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return None


def _older(mtime: float | None, seconds: float) -> bool:
    return mtime is None or time.time() - mtime >= seconds


def _date(mtime: float) -> datetime:
    return datetime.fromtimestamp(mtime, UTC)


def _load(path: Path) -> _Copy | None:
    mtime = _mtime(path)
    if mtime is None:
        return None
    try:
        return _Copy(parse_index(path.read_bytes()), mtime)
    except ValueError:
        logger.warning("The stored Katalog index does not parse", exc_info=True)
        return None


def _fetch(url: str, path: Path) -> KatalogIndex:
    """Replace the copy at `path` with the index at `url` once it parses in full."""
    data = _download(f"{url}/index.json")
    index = parse_index(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)  # noqa: SIM115
    try:
        with handle:
            handle.write(data)
        os.replace(handle.name, path)  # noqa: PTH105
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise
    return index


def _download(url: str) -> bytes:
    """Return the body of `url`, capped in size and in total time.

    No redirects, cookies or credentials. The environment only names proxies.
    """
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    data = bytearray()
    with (
        httpx.Client(
            timeout=_TIMEOUT_SECONDS, headers={"User-Agent": _USER_AGENT}
        ) as client,
        client.stream("GET", url) as response,
    ):
        if response.status_code != httpx.codes.OK:
            msg = f"the Katalog answered {response.status_code}"
            raise httpx.HTTPStatusError(
                msg, request=response.request, response=response
            )
        for chunk in response.iter_bytes():
            data += chunk
            if len(data) > _MAX_BYTES:
                msg = f"the index is over {_MAX_BYTES} bytes"
                raise ValueError(msg)
            if time.monotonic() > deadline:
                msg = f"the index took over {_TIMEOUT_SECONDS} seconds"
                raise TimeoutError(msg)
    return bytes(data)
