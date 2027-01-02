"""A cluster run's fetch and send of many files against the app's own limit."""

import hashlib
import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.main import create_app
from runner.plugin.pypsa_app_snapshot import FileRow, Header, HttpStore, StoreError
from runner.plugin.pypsa_app_snapshot._site import deliver, materialise_site, propose
from tests.support.live_run import live_run
from tests.support.ratelimit import limit_tiers
from tests.support.store_wire import HOST, StoreWire, WireClock, store_wire
from tests.support.worker import IdleWorker

MANY = 2500
FEW = 40
LOW = "30/minute"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {
        "mode": "server",
        "infra": {
            "redis_url": "redis://:pw@localhost:6379/0",
            "ratelimit_enabled": False,
        },
    }


@pytest.fixture
def real_app(db: Session, bkt: Bucket) -> FastAPI:
    """The app as it mounts the store, with no limiter yet."""
    return create_app(worker_factory=IdleWorker, require_local_token=False)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> WireClock:
    return WireClock(monkeypatch)


@pytest.fixture
def wire(
    real_app: FastAPI,
    clock: WireClock,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[StoreWire]:
    with store_wire(real_app, monkeypatch) as wire:
        yield wire


@dataclass
class ClusterRun:
    """A live run in its own project and the directories of its site."""

    id: str
    project_id: str
    store: HttpStore
    root: Path

    @property
    def workdir(self) -> Path:
        return self.root / "work"

    @property
    def tier(self) -> Path:
        return self.root / "tier"

    @property
    def control(self) -> Path:
        return self.root / "control"


@pytest.fixture
def new_run(db: Session, tmp_path: Path) -> Callable[[], ClusterRun]:
    def make() -> ClusterRun:
        run, token = live_run(db)
        root = tmp_path / str(run.id)
        (root / "work").mkdir(parents=True)
        return ClusterRun(
            str(run.id),
            str(run.project_id),
            HttpStore(HOST, token, str(run.project_id)),
            root,
        )

    return make


def _content(run: ClusterRun, i: int) -> bytes:
    return f"{run.id} {i}\n".encode()


def _publish_files(run: ClusterRun, bkt: Bucket, count: int) -> None:
    rows = []
    for i in range(count):
        data = _content(run, i)
        digest = hashlib.sha256(data).hexdigest()
        bkt.put_bytes(f"objects/{digest}", data)
        rows.append(FileRow(f"in/{i}.txt", digest, len(data), 5, 0o644))
    header = Header(version=None, base_version=0, run_id=run.id, cause="run")
    run.store.publish(header, rows, [])


def _propose_files(run: ClusterRun, count: int) -> None:
    (run.workdir / "out").mkdir()
    for i in range(count):
        (run.workdir / "out" / f"{i}.txt").write_bytes(_content(run, i))
    propose(
        run.workdir,
        run.tier,
        run.control,
        run_id=run.id,
        project_id=run.project_id,
    )


def _send(run: ClusterRun) -> dict:
    return deliver(run.control, run.tier, run.store)


def _assert_fetched(run: ClusterRun, count: int) -> None:
    for i in range(count):
        assert (run.workdir / "in" / f"{i}.txt").read_bytes() == _content(run, i)


def _assert_committed(run: ClusterRun, count: int) -> None:
    assert not (run.control / "proposal.json").exists()
    snapshot = run.store.snapshot(None)
    assert snapshot is not None
    assert {f.path for f in snapshot.files} == {f"out/{i}.txt" for i in range(count)}


def _fetch(
    app: FastAPI,
    wire: StoreWire,
    run: ClusterRun,
    bkt: Bucket,
    count: int,
    **tiers: str,
) -> None:
    _publish_files(run, bkt, count)
    limit_tiers(app, **tiers)
    wire.statuses.clear()
    materialise_site(run.workdir, run.tier, run.store)
    _assert_fetched(run, count)


@pytest.mark.slow
def test_thousands_of_files_are_fetched_on_default_limits(
    real_app: FastAPI,
    wire: StoreWire,
    new_run: Callable[[], ClusterRun],
    bkt: Bucket,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fetch(real_app, wire, new_run(), bkt, MANY)

    assert f"materialise: fetched {MANY}/{MANY}" in capsys.readouterr().out
    assert set(wire.statuses) <= {200, 307, 429}


@pytest.mark.slow
def test_thousands_of_new_files_are_sent_on_default_limits(
    real_app: FastAPI,
    wire: StoreWire,
    new_run: Callable[[], ClusterRun],
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = new_run()
    _propose_files(run, MANY)
    limit_tiers(real_app)

    done = _send(run)

    assert done["version"] == 1
    assert 429 in wire.statuses
    assert set(wire.statuses) <= {200, 429}
    assert f"deliver: sent {MANY}/{MANY}" in capsys.readouterr().out
    _assert_committed(run, MANY)


def test_a_fetch_over_the_limit_waits_and_finishes(
    real_app: FastAPI,
    wire: StoreWire,
    new_run: Callable[[], ClusterRun],
    bkt: Bucket,
) -> None:
    _fetch(real_app, wire, new_run(), bkt, FEW, store=LOW)

    assert 429 in wire.statuses
    assert set(wire.statuses) <= {200, 307, 429}


def test_a_sending_over_the_limit_waits_and_commits(
    real_app: FastAPI,
    wire: StoreWire,
    new_run: Callable[[], ClusterRun],
) -> None:
    run = new_run()
    _propose_files(run, FEW)
    limit_tiers(real_app, store=LOW)

    done = _send(run)

    assert done["version"] == 1
    assert 429 in wire.statuses
    assert set(wire.statuses) <= {200, 429}
    _assert_committed(run, FEW)


def test_two_runs_sending_from_one_address_are_refused_each_by_its_own_count(
    real_app: FastAPI,
    wire: StoreWire,
    new_run: Callable[[], ClusterRun],
    caplog: pytest.LogCaptureFixture,
) -> None:
    runs = [new_run(), new_run()]
    for run in runs:
        _propose_files(run, FEW)
    limit_tiers(real_app, store=LOW)
    together = threading.Barrier(len(runs))

    def send(run: ClusterRun) -> dict:
        together.wait(timeout=30)
        return _send(run)

    with caplog.at_level(logging.WARNING), ThreadPoolExecutor(len(runs)) as pool:
        done = list(pool.map(send, runs))

    assert [d["version"] for d in done] == [1, 1]
    refused = {r.key for r in caplog.records if r.message == "Rate limit exceeded"}
    assert refused == {f"run:{run.id}" for run in runs}
    for run in runs:
        _assert_committed(run, FEW)


def test_a_sending_cut_off_halfway_continues_with_the_missing_files(
    real_app: FastAPI,
    wire: StoreWire,
    new_run: Callable[[], ClusterRun],
) -> None:
    run = new_run()
    _propose_files(run, FEW)
    limit_tiers(real_app, store=LOW)
    wire.cut_after(FEW // 2)
    with pytest.raises(StoreError):
        _send(run)
    assert (run.control / "proposal.json").exists()
    first = list(wire.puts)
    assert len(first) == FEW // 2
    wire.mend()
    wire.puts.clear()

    done = _send(run)

    assert done["version"] == 1
    assert len(wire.puts) == FEW - len(first)
    assert not set(wire.puts) & set(first)
    _assert_committed(run, FEW)
