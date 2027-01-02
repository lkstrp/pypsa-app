"""What the HTTP store accepts from the server."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import threading
import traceback
import types
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import (
    FileRow,
    Header,
    Producer,
    StoreError,
    publish,
    upload_blob,
)
from runner.plugin.pypsa_app_snapshot._client import put_part
from tests.support.fakes.flaky import Reply, answers, refusal
from tests.support.fakes.rate_limited import rate_limited
from tests.support.presigned import FAILURES, assert_unsigned, failing_url

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.flaky import FakeClock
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
    store: HttpStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(StoreError):
        store.fetch(GOOD, tmp_path / "out")


def test_repro_a_rate_limited_chunked_completion_is_retried(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    calls = rate_limited(monkeypatch, 1)

    store.complete_upload(GOOD, 2, [GOOD, GOOD])

    assert len(calls) == 2


@pytest.mark.parametrize(
    ("header", "wait"), [(None, 1), ("0", 1), ("soon", 1), ("7", 7), ("99", 60)]
)
def test_a_refusal_waits_as_long_as_it_says_within_bounds(
    store: HttpStore,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    header: str | None,
    wait: int,
) -> None:
    answers(monkeypatch, refusal(429, header), Reply(b'{"state": "present"}'))

    assert store.request_upload(GOOD, 1).state == "present"
    assert clock.sleeps == [wait]


def test_a_store_that_always_refuses_is_given_up_after_600_seconds(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    calls = answers(monkeypatch, refusal(429, "60"))

    with pytest.raises(StoreError, match="429"):
        store.complete_upload(GOOD, 2, [GOOD, GOOD])

    assert clock.now == 600
    assert len(calls) == 11


@pytest.mark.parametrize(
    "failure",
    [
        refusal(500),
        refusal(503),
        urllib.error.URLError("refused"),
        TimeoutError(),
        http.client.RemoteDisconnected(),
        Reply(b"{", broken=True),
    ],
    ids=["500", "503", "refused", "timeout", "disconnected", "cut_off"],
)
def test_a_broken_call_is_tried_five_more_times(
    store: HttpStore,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    failure: object,
) -> None:
    calls = answers(monkeypatch, failure)

    with pytest.raises(StoreError) as err:
        store.request_upload(GOOD, 1)

    assert clock.sleeps == [1, 2, 4, 8, 16]
    assert len(calls) == 6
    assert "Broken" not in "".join(traceback.format_exception(err.value))


def test_refusals_do_not_use_up_the_tries_of_a_broken_call(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    calls = answers(
        monkeypatch,
        *[refusal(503)] * 5,
        *[refusal(429)] * 20,
        Reply(b'{"state": "present"}'),
    )

    assert store.request_upload(GOOD, 1).state == "present"
    assert len(calls) == 26


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_any_other_refusal_is_not_retried(
    store: HttpStore,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    status: int,
) -> None:
    calls = answers(monkeypatch, refusal(status))

    with pytest.raises(StoreError, match=str(status)):
        store.request_upload(GOOD, 1)

    assert len(calls) == 1


def test_a_publish_whose_answer_is_lost_returns_the_first_result(
    store: HttpStore,
    api: FakeStoreApi,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    real = urllib.request.urlopen
    timeouts: list[float] = []

    def lose_the_first(request: urllib.request.Request, **kwargs: float) -> object:
        timeouts.append(kwargs["timeout"])
        answer = real(request, **kwargs)
        if len(timeouts) == 1:
            raise TimeoutError
        return answer

    monkeypatch.setattr(urllib.request, "urlopen", lose_the_first)

    published = store.publish(Header(version=None, base_version=0), [], [])

    assert published.version == 1
    assert len(api.snapshots[store.project_id]) == 1
    assert timeouts == [300, 300]


def test_only_a_publish_waits_longer_for_its_answer(
    store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeouts: list[float] = []

    def urlopen(_request: object, **kwargs: float) -> Reply:
        timeouts.append(kwargs["timeout"])
        return Reply(b'{"state": "present"}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    store.request_upload(GOOD, 1)

    assert timeouts == [30]


@pytest.mark.parametrize("failure", [refusal(429), refusal(503)], ids=["429", "503"])
def test_a_part_is_sent_again_only_when_asked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    failure: object,
) -> None:
    source = tmp_path / "blob"
    source.write_bytes(b"x")
    url = "http://127.0.0.1:1/bucket/blob"
    calls = answers(monkeypatch, failure, Reply(b""))

    with pytest.raises(StoreError):
        put_part(url, source, 0, 1, GOOD)
    assert (len(calls), clock.sleeps) == (1, [])

    calls = answers(monkeypatch, failure, Reply(b""))
    put_part(url, source, 0, 1, GOOD, retry=True)
    assert len(calls) == 2


def test_a_part_sent_again_is_read_from_its_start(
    store: HttpStore,
    api: FakeStoreApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    source = tmp_path / "blob"
    source.write_bytes(b"x")
    real = urllib.request.urlopen
    puts: list[str] = []

    def break_the_first(request: urllib.request.Request, **kwargs: float) -> object:
        if request.get_method() == "PUT":
            puts.append(request.full_url)
            if len(puts) == 1:
                request.data.read()
                raise ConnectionResetError
        return real(request, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", break_the_first)

    assert upload_blob(store, GOOD, 1, source, retry=True)
    assert api.blobs[GOOD] == b"x"
    assert len(puts) == 2


def test_a_part_that_cannot_be_read_from_disk_is_not_sent_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    source = tmp_path / "blob"
    source.write_bytes(b"x")
    calls: list[object] = []

    def bad_disk(*_a: object) -> bytes:
        raise OSError(errno.EIO, "bad disk")

    def urlopen(request: urllib.request.Request, **_k: object) -> None:
        calls.append(request)
        request.data._f = types.SimpleNamespace(read=bad_disk)
        try:
            request.data.read()
        except OSError as e:
            raise urllib.error.URLError(e) from e

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(StoreError, match="bad disk"):
        put_part("http://127.0.0.1:1/b", source, 0, 1, GOOD, retry=True)

    assert len(calls) == 1


@pytest.mark.parametrize(("parts", "most"), [([GOOD], 1), (None, 2)])
def test_one_join_runs_at_a_time(
    store: HttpStore,
    monkeypatch: pytest.MonkeyPatch,
    parts: list[str] | None,
    most: int,
) -> None:
    inside: list[int] = []
    peak: list[int] = []
    meet = threading.Barrier(2)

    def urlopen(*_a: object, **_k: object) -> Reply:
        inside.append(1)
        peak.append(len(inside))
        with contextlib.suppress(threading.BrokenBarrierError):
            meet.wait(timeout=0.5)
        inside.pop()
        return Reply(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: store.complete_upload(GOOD, 1, parts), range(2)))

    assert max(peak) == most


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
    clock: FakeClock,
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
    store: HttpStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise http.client.InvalidURL("/bucket/blob?X-Amz-Signature=sig-in-redirect")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(StoreError, match="InvalidURL") as error:
        store.fetch(GOOD, tmp_path / "out")

    assert "sig-in-redirect" not in "".join(traceback.format_exception(error.value))
