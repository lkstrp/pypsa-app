"""Downloading the Katalog's files into the disk store."""

from __future__ import annotations

import hashlib
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import (
    BlobCorruptError,
    BlobGoneError,
    NotFoundError,
    UnavailableError,
)
from pypsa_app.backend.services.katalog import blobs, index
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import local_store
from tests.support.hubstore import hub_bucket
from tests.support.katalog import FakeKatalog, write_run
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.bucket.client import Bucket


@pytest.fixture(autouse=True)
def _configured(katalog: FakeKatalog, tmp_path: Path) -> None:
    settings_override(
        katalog={"url": katalog.url}, app={"data_dir": str(tmp_path / "data")}
    )


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    yield from hub_bucket(monkeypatch)


def publish_alpha(katalog: FakeKatalog, tmp_path: Path) -> tuple[str, bytes]:
    """Publish `alpha` and read the index, return its network's hash and bytes."""
    katalog.publish(write_run(tmp_path / "runs", "alpha"))
    index.read_index()
    katalog.requests.clear()
    data = (tmp_path / "runs" / "alpha" / "networks" / "solved_2030.nc").read_bytes()
    return hashlib.sha256(data).hexdigest(), data


def files_in_store() -> list[Path]:
    """Every file under the disk store's objects."""
    return [p for p in (local_store().root / "objects").rglob("*") if p.is_file()]


def test_parallel_callers_download_a_file_once_read_only(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(blobs.fetch, [sha256, sha256])

    assert first == second
    assert first.read_bytes() == data
    assert stat.S_IMODE(first.stat().st_mode) == 0o444
    assert katalog.requests == [f"/objects/{sha256}"]
    assert files_in_store() == [first]


@pytest.mark.parametrize(
    ("served", "cause"),
    [
        (lambda data: bytes(len(data)), ""),
        (lambda data: data + b"more", "is over"),
    ],
    ids=["same size", "oversized"],
)
def test_a_wrong_body_is_refused_and_leaves_nothing(
    katalog: FakeKatalog, tmp_path: Path, served, cause: str
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)
    katalog.swap_object(sha256, served(data))

    with pytest.raises(BlobCorruptError) as refused:
        blobs.fetch(sha256)

    assert refused.value.digest == sha256
    # Without the download's size cap an oversized body would be read in full
    assert cause in str(refused.value.__cause__)
    assert files_in_store() == []


@pytest.mark.parametrize("fail", ["dropped", "redirected", "unreachable"])
def test_a_katalog_without_the_file_is_unavailable(
    katalog: FakeKatalog, tmp_path: Path, fail: str
) -> None:
    sha256, _ = publish_alpha(katalog, tmp_path)
    if fail == "dropped":
        katalog.drop_object(sha256)
    elif fail == "redirected":
        katalog.redirect()
    else:
        katalog.stop()

    with pytest.raises(UnavailableError):
        blobs.fetch(sha256)

    assert files_in_store() == []


@pytest.mark.parametrize("held", [b"fake", None], ids=["other-size", "same-size"])
def test_a_swapped_file_in_the_store_is_downloaded_again(
    katalog: FakeKatalog, tmp_path: Path, held: bytes | None
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)
    path = blobs.fetch(sha256)
    path.unlink()
    path.write_bytes(bytes(len(data)) if held is None else held)

    assert blobs.fetch(sha256).read_bytes() == data


def test_an_unnamed_digest_makes_no_request(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    publish_alpha(katalog, tmp_path)

    assert not blobs.names("f" * 64)
    with pytest.raises(NotFoundError):
        blobs.fetch("f" * 64)

    assert katalog.requests == []


def test_a_retired_versions_file_still_downloads(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)
    katalog.withdraw("alpha", "gone", now=datetime.now(UTC) - timedelta(days=29))
    settings_override(app={"data_dir": str(tmp_path / "later")})
    index.read_index()

    assert blobs.fetch(sha256).read_bytes() == data


def test_fetch_into_tier_prefers_the_bucket(
    katalog: FakeKatalog, store: Bucket, tmp_path: Path
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)
    store.put_bytes(f"objects/{sha256}", data)

    assert hub.fetch_into_tier(sha256, len(data)).read_bytes() == data

    assert katalog.requests == []


def test_fetch_into_tier_takes_what_the_bucket_lacks_from_the_katalog(
    katalog: FakeKatalog, store: Bucket, tmp_path: Path
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)

    assert hub.fetch_into_tier(sha256, len(data)).read_bytes() == data
    with pytest.raises(NotFoundError):
        hub.fetch_into_tier("f" * 64, 1)

    assert katalog.requests == [f"/objects/{sha256}"]


def test_fetch_into_tier_without_a_bucket_uses_the_katalog_for_what_it_names(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    sha256, data = publish_alpha(katalog, tmp_path)

    assert hub.fetch_into_tier(sha256, len(data)).read_bytes() == data
    # No cluster is configured, so asking them finds the file gone.
    with pytest.raises(BlobGoneError, match="cluster"):
        hub.fetch_into_tier("f" * 64, 1)
    assert katalog.requests == [f"/objects/{sha256}"]
