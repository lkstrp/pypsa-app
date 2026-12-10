"""Site sweep: tier objects by idle days and cap, live links, envs and workdirs."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from typing import TYPE_CHECKING

import pytest

from runner.contentstore import DirectoryStore
from runner.envstore import EnvStore
from runner.plugin.pypsa_app_snapshot.uses import (
    TOUCH_INTERVAL_S,
    touch_use,
    use_record,
)
from runner.sitesweep import live_digests, prune_envs, prune_workdirs, sweep

if TYPE_CHECKING:
    from pathlib import Path

DAY = 86400
NOW = 1_800_000_000.0


def _blob(store: DirectoryStore, data: bytes) -> str:
    """Write `data` as an object directly, with no use record."""
    digest = hashlib.sha256(data).hexdigest()
    path = store.root / "objects" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o444)
    return digest


def _use(root: Path, digest: str, when: float) -> None:
    rec = use_record(root, digest)
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.touch()
    os.utime(rec, (when, when))


@pytest.fixture
def store(tmp_path: Path) -> DirectoryStore:
    return DirectoryStore(tmp_path / "tier")


def _exists(store: DirectoryStore, digest: str) -> bool:
    return (store.root / "objects" / digest[:2] / digest).exists()


def test_idle_objects_go_and_recent_ones_stay(store):
    old = _blob(store, b"old")
    fresh = _blob(store, b"fresh")
    clock = (store.root / "objects" / old[:2] / old).stat().st_ctime + 100 * DAY
    _use(store.root, old, clock - 40 * DAY)
    _use(store.root, fresh, clock - DAY)
    result = sweep(store.root, cap_bytes=None, idle_days=30, protect=set(), now=clock)

    assert result.deleted == [old]
    assert not _exists(store, old)
    assert _exists(store, fresh)
    assert not use_record(store.root, old).exists()


def test_an_object_used_mid_pass_is_not_deleted(store):
    digest = _blob(store, b"busy")
    _use(store.root, digest, 0.0)

    class UsedWhenChecked:
        """A protect set whose lookup, made after the listing, records a use."""

        def __contains__(self, item: object) -> bool:
            _use(store.root, digest, time.time() + 1)
            return False

        def __iter__(self):
            return iter(())

        def __len__(self) -> int:
            return 0

    result = sweep(store.root, cap_bytes=None, idle_days=0, protect=UsedWhenChecked())

    assert result.deleted == []
    assert _exists(store, digest)


def test_cap_evicts_least_recently_used_first(store):
    a, b, c = (_blob(store, bytes([i]) * 10) for i in range(3))
    clock = NOW
    for i, d in enumerate((a, b, c)):
        _use(store.root, d, clock - (3 - i) * 1000)
    result = sweep(store.root, cap_bytes=15, idle_days=None, protect=set(), now=clock)

    assert result.deleted == [a, b]
    assert _exists(store, c)
    assert result.kept_bytes == 10


def test_protected_objects_survive_idle_and_cap(store):
    keep = _blob(store, b"keep")
    gone = _blob(store, b"gone")
    clock = NOW
    _use(store.root, keep, clock - 90 * DAY)
    _use(store.root, gone, clock - 90 * DAY)

    sweep(store.root, cap_bytes=0, idle_days=1, protect={keep}, now=clock)

    assert _exists(store, keep)
    assert not _exists(store, gone)


def test_ctime_counts_as_use_when_no_record(store):
    d = _blob(store, b"x")
    clock = (store.root / "objects" / d[:2] / d).stat().st_ctime + 5

    sweep(store.root, cap_bytes=None, idle_days=1, protect=set(), now=clock)

    assert _exists(store, d)


def test_busy_fill_survives(store):
    d = _blob(store, b"busy")
    _use(store.root, d, NOW - 90 * DAY)
    marker = store.root / "objects" / d[:2] / f"{d}.partial"
    fd = os.open(marker, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        sweep(store.root, cap_bytes=0, idle_days=1, protect=set(), now=NOW)
        assert _exists(store, d)
    finally:
        os.close(fd)
    sweep(store.root, cap_bytes=0, idle_days=1, protect=set(), now=NOW)
    assert not _exists(store, d)


def test_touching_a_use_leaves_the_object_mtime(store, tmp_path):
    src = tmp_path / "f"
    src.write_bytes(b"stamped")
    d = store.put(src)
    path = store.local_path(d)
    os.utime(path, ns=(946684800 * 10**9,) * 2)
    use_record(store.root, d).unlink()

    store.local_path(d)
    with store.open(d):
        pass

    assert path.stat().st_mtime_ns == 946684800 * 10**9
    assert use_record(store.root, d).exists()


def test_touch_use_is_throttled(tmp_path):
    d = "ab" * 32
    touch_use(tmp_path, d, now=NOW)
    touch_use(tmp_path, d, now=NOW + TOUCH_INTERVAL_S - 1)
    assert use_record(tmp_path, d).stat().st_mtime == NOW
    touch_use(tmp_path, d, now=NOW + TOUCH_INTERVAL_S + 1)
    assert use_record(tmp_path, d).stat().st_mtime == NOW + TOUCH_INTERVAL_S + 1


def test_live_digests_reads_links_and_proposals(store, tmp_path):
    linked = _blob(store, b"linked")
    unlinked = _blob(store, b"loose")
    prop_file = _blob(store, b"pf")
    prop_blob = _blob(store, b"pb")
    work = tmp_path / "wd"
    (work / "sub").mkdir(parents=True)
    (work / "sub" / "f").symlink_to(store.root / "objects" / linked[:2] / linked)
    (work / "plain").write_text("x")
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    (ctl / "proposal.json").write_text(
        json.dumps(
            {
                "files": [{"hash": prop_file}],
                "blobs": [{"hash": prop_blob}],
                "bundle_hash": None,
            }
        )
    )

    live = live_digests([work], [ctl, tmp_path / "no-ctl"])

    assert live == {linked, prop_file, prop_blob}
    assert unlinked not in live


def test_live_digests_refuses_a_corrupt_proposal(tmp_path):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    (ctl / "proposal.json").write_text("{")
    with pytest.raises(ValueError, match="Expecting"):
        live_digests([], [ctl])


def test_live_workdir_links_and_proposal_blobs_survive_a_sweep(store, tmp_path):
    linked = _blob(store, b"linked")
    proposed = _blob(store, b"proposed")
    stale = _blob(store, b"stale")
    work = tmp_path / "wd"
    work.mkdir()
    (work / "f").symlink_to(store.root / "objects" / linked[:2] / linked)
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    (ctl / "proposal.json").write_text(
        json.dumps({"files": [], "blobs": [{"hash": proposed}]})
    )
    for d in (linked, proposed, stale):
        _use(store.root, d, NOW - 90 * DAY)

    sweep(
        store.root,
        cap_bytes=0,
        idle_days=1,
        protect=live_digests([work], [ctl]),
        now=NOW,
    )

    assert (work / "f").read_bytes() == b"linked"
    assert _exists(store, proposed)
    assert not _exists(store, stale)


def _env(envs: Path, name: str, age_days: float) -> str:
    digest = hashlib.sha256(name.encode()).hexdigest()
    ready = envs / digest / "ready"
    ready.parent.mkdir(parents=True)
    ready.write_text("")
    when = NOW - age_days * DAY
    os.utime(ready, (when, when))
    return digest


def test_envs_keep_referenced_and_recent(tmp_path):
    envs = tmp_path / "envs"
    referenced = _env(envs, "a", 90)
    idle = _env(envs, "b", 90)
    recent = _env(envs, "c", 1)

    removed = prune_envs(envs, {referenced}, 30, NOW)

    assert removed == [idle]
    assert (envs / referenced).exists()
    assert (envs / recent).exists()
    assert not (envs / idle).exists()


def test_busy_env_is_skipped(tmp_path):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    held = EnvStore._try_lock(envs / f"{idle}.lock")
    assert held is not None
    try:
        assert prune_envs(envs, set(), 30, NOW) == []
        assert (envs / idle).exists()
    finally:
        EnvStore._unlock(held)
    assert prune_envs(envs, set(), 30, NOW) == [idle]


def test_failed_env_removal_leaves_no_ready_file(tmp_path, monkeypatch):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)

    def boom(*_a, **_k):
        raise OSError("nope")

    monkeypatch.setattr("runner.sitesweep.shutil.rmtree", boom)

    assert prune_envs(envs, set(), 30, NOW) == []
    assert not (envs / idle / "ready").exists()


def _workdir(root: Path, name: str, size: int, age_days: float) -> Path:
    wd = root / name
    wd.mkdir(parents=True)
    f = wd / "data"
    f.write_bytes(b"x" * size)
    when = NOW - age_days * DAY
    os.utime(f, (when, when))
    os.utime(wd, (when, when))
    return wd


def test_prune_workdirs_idle_live_and_cap(tmp_path):
    root = tmp_path / "wds"
    idle = _workdir(root, "idle", 10, 90)
    live = _workdir(root, "live", 10, 90)
    a = _workdir(root, "a", 10, 2)
    b = _workdir(root, "b", 10, 1)
    clock = max(p.stat().st_ctime for p in (idle, live, a, b)) + 60

    removed = prune_workdirs(root, [live], None, None, clock)
    assert removed == []

    removed = prune_workdirs(root, [live], 30, None, clock + 100 * DAY)
    assert sorted(removed) == ["a", "b", "idle"]
    assert live.exists()
    assert not idle.exists()


def test_prune_workdirs_cap_drops_lru_not_live(tmp_path):
    root = tmp_path / "wds"
    old = _workdir(root, "old", 100, 5)
    live = _workdir(root, "live", 100, 9)
    new = _workdir(root, "new", 100, 1)
    clock = max(p.stat().st_ctime for p in (old, live, new)) + 60

    removed = prune_workdirs(root, [live], None, 150, clock)

    assert removed == ["old", "new"] or removed == ["new", "old"]
    assert live.exists()


def test_fetch_blob_and_place_record_a_use(tmp_path):
    from runner.plugin.pypsa_app_snapshot.client import FileRow
    from runner.plugin.pypsa_app_snapshot.materialise import _place, fetch_blob

    data = b"blob"
    d = hashlib.sha256(data).hexdigest()

    class Fake:
        def fetch(self, digest, dest):
            dest.write_bytes(data)

    tier = tmp_path / "tier"
    fetch_blob(Fake(), tier, d, len(data))
    assert use_record(tier, d).exists()
    use_record(tier, d).unlink()

    row = FileRow(path="f", hash=d, size=len(data), mtime_ns=None, mode=None)
    _place(row, tmp_path / "wd", tier, copy=False)
    assert use_record(tier, d).exists()
