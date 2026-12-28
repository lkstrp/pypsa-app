"""The Katalog's files, downloaded by hash into the disk store."""

import logging
from contextlib import nullcontext
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

import httpx

from pypsa_app.backend.errors import (
    BlobCorruptError,
    NotFoundError,
    UnavailableError,
)
from pypsa_app.backend.services.katalog.index import current_index, object_url
from pypsa_app.backend.workdir.paths import local_store
from runner.contentstore import Fill
from runner.plugin.pypsa_app_snapshot import StoreError, fetch_blob, hash_file

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 30.0
_USER_AGENT = "pypsa-app"


def http_client() -> httpx.Client:
    """Return a client for `fetch`, which keeps its connection between files.

    It stores no cookies, so none goes out with a later request.
    """
    return httpx.Client(
        timeout=_TIMEOUT_SECONDS,
        headers={"User-Agent": _USER_AGENT},
        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
    )


class _Source:
    """One object of the Katalog, as `fetch_blob` reads a store."""

    def __init__(self, size: int, client: httpx.Client | None) -> None:
        self.size = size
        self.client = client

    def fetch(self, digest: str, dest: Path) -> None:
        """Write the body to `dest`, cut off past the index's size.

        No redirects, cookies or credentials.
        """
        received = 0
        with (
            nullcontext(self.client) if self.client else http_client() as client,
            client.stream("GET", object_url(digest)) as response,
            dest.open("wb") as out,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes():
                received += len(chunk)
                if received > self.size:
                    msg = f"blob {digest} is over {self.size} bytes"
                    raise StoreError(msg)
                out.write(chunk)


def names(sha256: str) -> bool:
    """Whether the last good copy of the index names the object."""
    index = current_index()
    return index is not None and sha256 in index.named()


def _is_intact(path: Path, sha256: str, size: int) -> bool:
    return (
        not path.is_symlink()
        and path.stat().st_size == size
        and hash_file(path) == sha256
    )


def fetch(sha256: str, client: httpx.Client | None = None) -> Path:
    """Return the object in the disk store, downloading it when it is not there.

    A file there that is not the object is replaced, as run VMs can write to the
    store. Refuses a digest the index does not name. Pass an `http_client` to fetch
    several files over one connection.
    """
    index = current_index()
    size = None if index is None else index.named().get(sha256)
    if size is None:
        msg = f"The Katalog does not list the file {sha256}"
        raise NotFoundError(msg)
    store = local_store()
    while not isinstance(claim := store.begin(sha256), Fill):
        path = store.local_path(sha256)
        if _is_intact(path, sha256, size):
            return path
        logger.warning(
            "A stored Katalog file does not match its hash, fetching it again",
            extra={"digest": sha256},
        )
        path.unlink(missing_ok=True)
    with claim:
        try:
            fetch_blob(_Source(size, client), store.root, sha256, size)
        except StoreError as exc:
            msg = f"The Katalog's file {sha256} does not match its hash"
            raise BlobCorruptError(msg, sha256) from exc
        except httpx.HTTPError as exc:
            msg = f"The Katalog did not deliver the file {sha256}"
            raise UnavailableError(msg) from exc
    return store.local_path(sha256)
