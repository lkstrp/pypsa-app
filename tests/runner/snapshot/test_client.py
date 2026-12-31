"""What the HTTP store accepts from the server."""

from __future__ import annotations

import hashlib
import http.client
import time
import traceback
import urllib.request
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import (
    FileRow,
    Header,
    Producer,
    StoreError,
    publish,
)
from runner.plugin.pypsa_app_snapshot._client import put_part
from tests.support.fakes.rate_limited import rate_limited
from tests.support.presigned import FAILURES, assert_unsigned, failing_url

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi

GOOD = hashlib.sha256(b"x").hexdigest()


def _publish_one(workdir: Path, tier: Path, store: HttpStore) -> None:
    (workdir / "a.txt").write_bytes(b"x")
    publish(workdir, tier, store, base=None, producer=Producer("write"))


@pytest.mark.parametrize(
    ("path", "digest"),
    [
        ("../escape", GOOD),
        ("/abs", GOOD),
        ("a//b", GOOD),
        ("a/./b", GOOD),
        ("a.txt", "ABC"),
        ("a.txt", GOOD.upper()),
    ],
)
def test_unsafe_rows_are_refused(
    workdir: Path,
    tier: Path,
    store: HttpStore,
    api: FakeStoreApi,
    path: str,
    digest: str,
) -> None:
    _publish_one(workdir, tier, store)
    api.snapshots[store.project_id][-1]["files"][0].update(path=path, hash=digest)
    with pytest.raises(StoreError):
        store.snapshot(None)


def test_the_mode_is_masked_to_permission_bits(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    _publish_one(workdir, tier, store)
    api.snapshots[store.project_id][-1]["files"][0]["mode"] = 0o104755
    snap = store.snapshot(None)
    assert snap is not None
    assert snap.files[0].mode == 0o755


def test_a_timeout_while_fetching_is_a_store_error(
    store: HttpStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(StoreError):
        store.fetch(GOOD, tmp_path / "out")


def test_repro_a_rate_limited_chunked_completion_is_retried(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = rate_limited(monkeypatch, 1)

    store.complete_upload(GOOD, 2, [GOOD, GOOD])

    assert len(calls) == 2


def test_a_completion_waits_out_a_long_join_before_it_raises(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import email.message
    import io
    import urllib.error

    calls: list[str] = []
    sleeps: list[float] = []

    def limited(request: urllib.request.Request, **_k: object) -> None:
        calls.append(request.full_url)
        headers = email.message.Message()
        headers["Retry-After"] = "99"
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", headers, io.BytesIO(b"")
        )

    monkeypatch.setattr(urllib.request, "urlopen", limited)
    monkeypatch.setattr(time, "sleep", sleeps.append)

    with pytest.raises(StoreError, match="429"):
        store.complete_upload(GOOD, 2, [GOOD, GOOD])

    assert len(calls) == 21
    assert sleeps == [30] * 20


def test_a_parts_request_outlasts_the_retries_of_other_calls(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = rate_limited(monkeypatch, 20, b'{"urls": [null]}')
    monkeypatch.setattr(time, "sleep", lambda _: None)

    assert store.request_parts(GOOD, 2, [GOOD]) == [None]
    assert len(calls) == 21


def test_entries_are_read_and_a_snapshot_without_them_reads_empty(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    _publish_one(workdir, tier, store)
    stored = api.snapshots[store.project_id][-1]
    stored.pop("entries", None)
    snap = store.snapshot(None)
    assert snap is not None
    assert snap.entries == []

    stored["entries"] = [
        {"path": "d", "kind": "dir", "mtime_ns": 5, "mode": 0o40755},
        {"path": "x/l", "kind": "link", "target": "../a.txt", "mtime_ns": 6},
    ]
    snap = store.snapshot(None)
    assert snap is not None
    assert [(e.path, e.kind, e.target, e.mode) for e in snap.entries] == [
        ("d", "dir", None, 0o755),
        ("x/l", "link", "../a.txt", None),
    ]


@pytest.mark.parametrize(
    "entry",
    [
        {"path": "l", "kind": "link", "target": "/etc/hosts"},
        {"path": "l", "kind": "link", "target": "../x"},
        {"path": "l", "kind": "link", "target": ".git/config"},
        {"path": "l", "kind": "link", "target": "."},
        {"path": "l", "kind": "link"},
        {"path": "../l", "kind": "dir"},
        {"path": "d", "kind": "dir", "target": "a.txt"},
        {"path": "d", "kind": "socket"},
    ],
)
def test_unsafe_entries_are_refused(
    workdir: Path,
    tier: Path,
    store: HttpStore,
    api: FakeStoreApi,
    entry: dict[str, object],
) -> None:
    _publish_one(workdir, tier, store)
    api.snapshots[store.project_id][-1]["entries"] = [entry]
    with pytest.raises(StoreError):
        store.snapshot(None)


def test_a_publish_waits_out_a_spent_budget_but_an_upload_request_does_not(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = rate_limited(
        monkeypatch, 20, b'{"version": 1, "written": true, "merged": false}'
    )
    monkeypatch.setattr(time, "sleep", lambda _: None)

    published = store.publish(Header(version=1, base_version=0), [], [])

    assert published.version == 1
    assert len(calls) == 21
    calls.clear()
    with pytest.raises(StoreError, match="429"):
        store.request_upload(GOOD, 1)
    assert len(calls) == 4


def test_the_git_fields_survive_publish_and_read(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    _publish_one(workdir, tier, store)  # uploads the blob of b"x"
    digest = hashlib.sha256(b"x").hexdigest()
    header = Header(
        version=2,
        base_version=1,
        git_sha="1" * 40,
        tracked_links={"d/l": "../a.txt"},
    )
    files = [FileRow("a.txt", digest, 1, 5, 0o644, tracked=True)]

    store.publish(header, files, [])
    snap = store.snapshot(None)

    assert snap is not None
    got = snap.header
    assert got.git_sha == "1" * 40
    assert got.tracked_links == {"d/l": "../a.txt"}
    assert [f.tracked for f in snap.files] == [True]


@pytest.mark.parametrize(
    "git",
    [
        {"tracked_links": {"l": "/etc/hosts"}},
        {"tracked_links": {"l": "../x"}},
        {"tracked_links": {"../l": "a"}},
        {"tracked_links": {"l": ".git"}},
        {"tracked_links": {"l": "d", "l/m": "a"}},
        {"tracked_links": {"l": 1}},
        {"tracked_links": ["l"]},
        {"git_sha": "1" * 39},
        {"git_sha": "A" * 40},
    ],
)
def test_unsafe_git_fields_are_refused(
    workdir: Path,
    tier: Path,
    store: HttpStore,
    api: FakeStoreApi,
    git: dict[str, object],
) -> None:
    _publish_one(workdir, tier, store)
    api.snapshots[store.project_id][-1].update(git)
    with pytest.raises(StoreError):
        store.snapshot(None)


@pytest.mark.parametrize("field", ["tracked", "git_sha", "tracked_links"])
def test_a_snapshot_without_a_git_field_is_refused(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi, field: str
) -> None:
    _publish_one(workdir, tier, store)
    snapshot = api.snapshots[store.project_id][-1]
    del (snapshot["files"][0] if field == "tracked" else snapshot)[field]

    with pytest.raises(StoreError):
        store.snapshot(None)


@pytest.mark.parametrize("call", ["put_part", "request"])
@pytest.mark.parametrize("failure", FAILURES)
def test_an_error_about_a_presigned_url_leaves_out_its_query(
    store: HttpStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    call: str,
) -> None:
    url, signature = failing_url(failure, monkeypatch)
    source = tmp_path / "blob"
    source.write_bytes(b"x")

    calls = {
        "put_part": lambda: put_part(url, source, 0, 1, GOOD),
        "request": lambda: store._request("PUT", url),
    }

    with pytest.raises(StoreError) as error:
        calls[call]()

    assert_unsigned(error.value, signature)


def test_a_redirect_to_an_invalid_url_leaves_out_its_query(
    store: HttpStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise http.client.InvalidURL("/bucket/blob?X-Amz-Signature=sig-in-redirect")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(StoreError, match="InvalidURL") as error:
        store.fetch(GOOD, tmp_path / "out")

    assert "sig-in-redirect" not in "".join(traceback.format_exception(error.value))
