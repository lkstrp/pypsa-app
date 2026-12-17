"""Site sweep: tier objects by idle days and cap, live links, envs and workdirs."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import math
import os
import shutil
import time
from typing import TYPE_CHECKING

import pytest

from runner import _sitesweep as sitesweep
from runner._sitesweep import (
    control_dirs,
    has_live_run,
    has_undelivered_proposal,
    live_digests,
    prune_envs,
    prune_workdirs,
    sweep,
)
from runner.calls._envstore import EnvStore
from runner.calls._locks import LEASES
from runner.contentstore import DirectoryStore
from runner.plugin.pypsa_app_snapshot import _guest_stat as guest_stat
from runner.plugin.pypsa_app_snapshot._guest_stat import GuestStat, guest_symlink_target
from runner.plugin.pypsa_app_snapshot._uses import (
    TOUCH_INTERVAL_S,
    touch_use,
    use_record,
)
from tests.support import sweep as sweep_support
from tests.support.waiting import fs_clock_past

if TYPE_CHECKING:
    from pathlib import Path

DAY = 86400
# ctime cannot be backdated, so the clock runs a fixed span ahead of the wall clock.
NOW = float(int(time.time())) + 40 * DAY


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
        _use(store.root, d, clock - (3 - i) * 10_000)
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


def test_a_guest_pseudo_symlink_into_the_tier_is_live(store, tmp_path, monkeypatch):
    digest = _blob(store, b"blob")
    blob = store.root / "objects" / digest[:2] / digest
    out = tmp_path / "wd" / "results" / "net.nc"
    out.parent.mkdir(parents=True)
    # What a STRICT mount leaves on the host for a guest symlink.
    out.write_text(str(blob))
    monkeypatch.setattr(
        guest_stat,
        "read_guest_stat_strict",
        lambda p: GuestStat(1000, 1000, 0o120777) if p == out else None,
    )
    assert guest_symlink_target(out) == str(blob)

    assert digest in live_digests([tmp_path / "wd"], [])


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_subtree_of_a_live_workdir_refuses_the_scan(store, tmp_path):
    digest = _blob(store, b"input")
    hidden = tmp_path / "wd" / "resources"
    hidden.mkdir(parents=True)
    (hidden / "input.nc").symlink_to(store.root / "objects" / digest[:2] / digest)
    hidden.chmod(0)
    try:
        with pytest.raises(OSError):  # noqa: PT011
            live_digests([tmp_path / "wd"], [])
    finally:
        hidden.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_runs_dir_does_not_read_as_no_live_run(tmp_path):
    runs = tmp_path / "wd/.pypsa-app/runs"
    (runs / "r1").mkdir(parents=True)  # no exitcode: live
    assert has_live_run(tmp_path / "wd")
    runs.chmod(0)
    try:
        assert has_live_run(tmp_path / "wd"), "listing error read as no runs"
        assert has_undelivered_proposal(tmp_path / "wd")
        with pytest.raises(PermissionError):
            control_dirs(tmp_path / "wd")
    finally:
        runs.chmod(0o700)


def test_control_dirs_is_empty_without_a_runs_dir(tmp_path):
    assert control_dirs(tmp_path / "absent") == []
    (tmp_path / "file").write_text("x")
    assert control_dirs(tmp_path / "file") == []
    assert not has_live_run(tmp_path / "absent")
    assert not has_undelivered_proposal(tmp_path / "absent")


def test_a_use_during_the_pass_inside_the_throttle_keeps_the_object(store, monkeypatch):
    digest = _blob(store, b"blob")
    started = NOW
    # Used a minute before the pass, so the next stamp is throttled.
    touch_use(store.root, digest, now=started - 60)
    real_held = sitesweep._fill_held

    def use_during_pass(marker):
        touch_use(store.root, digest, now=started + 1)
        return real_held(marker)

    monkeypatch.setattr(sitesweep, "_fill_held", use_during_pass)

    result = sweep(store.root, cap_bytes=0, idle_days=None, protect=set(), now=started)

    assert result.deleted == []
    assert _exists(store, digest)


def test_started_is_separate_from_the_idle_clock(store):
    digest = _blob(store, b"blob")
    _use(store.root, digest, NOW - 30 * 60)

    kept = sweep(
        store.root,
        cap_bytes=0,
        idle_days=None,
        protect=set(),
        now=NOW + 90 * DAY,
        started=NOW,
    )
    assert kept.deleted == []

    gone = sweep(
        store.root,
        cap_bytes=0,
        idle_days=None,
        protect=set(),
        now=NOW + 90 * DAY,
        started=NOW + 2 * TOUCH_INTERVAL_S,
    )
    assert gone.deleted == [digest]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_use_record_keeps_its_object(store):
    digest = _blob(store, b"blob")
    record = use_record(store.root, digest)
    _use(store.root, digest, NOW - 3600)
    record.parent.chmod(0)
    try:
        result = sweep(
            store.root, cap_bytes=None, idle_days=1, protect=(), now=NOW + 30 * DAY
        )
    finally:
        record.parent.chmod(0o755)

    assert result.deleted == []
    assert _exists(store, digest)


def test_a_proposal_written_after_the_victim_list_keeps_its_blobs(store, tmp_path):
    proposed = _blob(store, b"proposed")
    other = _blob(store, b"other")
    for d in (proposed, other):
        _use(store.root, d, NOW - 90 * DAY)
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    calls: list[int] = []

    def rescan() -> set[str]:
        calls.append(1)
        (ctl / "proposal.json").write_text(
            json.dumps({"files": [], "blobs": [{"hash": proposed}]})
        )
        return live_digests([], [ctl])

    result = sweep(
        store.root, cap_bytes=0, idle_days=1, protect=set(), now=NOW, rescan=rescan
    )

    assert calls == [1]
    assert _exists(store, proposed)
    assert result.deleted == [other]


def _env(envs: Path, name: str, age_days: float) -> str:
    return sweep_support.env(envs, name, age_days, now=NOW)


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

    monkeypatch.setattr("runner._sitesweep.shutil.rmtree", boom)

    assert prune_envs(envs, set(), 30, NOW) == []
    assert not (envs / idle / "ready").exists()


def test_env_taken_after_the_locked_check_is_restored_not_removed(
    tmp_path, monkeypatch
):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    real = sitesweep._ready_age
    calls = []

    def age_then_launch(env, now):
        age = real(env, now)
        calls.append(env)
        if len(calls) == 2:  # a launch reuses the env right after the locked stat
            os.utime(env / "ready", (now, now))
        return age

    monkeypatch.setattr(sitesweep, "_ready_age", age_then_launch)

    assert prune_envs(envs, set(), 30, NOW) == []
    assert (envs / idle / "ready").exists()
    assert not (envs / f".gone-{idle}").exists()


def _stuck_env(envs: Path, name: str) -> tuple[str, Path]:
    digest = _env(envs, name, 90)
    stuck = envs / digest / "lib"
    stuck.mkdir()
    (stuck / "x.so").write_text("x")
    return digest, stuck


@pytest.mark.skipif(os.geteuid() == 0, reason="root empties a 0o500 directory")
def test_failed_env_removal_is_retried_by_the_next_pass(tmp_path):
    envs = tmp_path / "envs"
    idle, stuck = _stuck_env(envs, "b")
    stuck.chmod(0o500)  # rmtree cannot empty it
    trashed = envs / f".gone-{idle}" / "lib"
    try:
        assert prune_envs(envs, set(), 30, NOW) == []
    finally:
        trashed.chmod(0o700)

    assert not (envs / idle).exists()
    assert prune_envs(envs, set(), 30, NOW + DAY) == [idle]
    assert not (envs / f".gone-{idle}").exists()


def test_failed_env_removal_is_retried_after_a_transient_error(tmp_path, monkeypatch):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    (envs / idle / "lib").write_text("payload")
    rmtree = sitesweep.shutil.rmtree

    def boom(*_a, **_k):
        raise OSError("transient")

    monkeypatch.setattr(sitesweep.shutil, "rmtree", boom)
    assert prune_envs(envs, set(), 30, NOW) == []
    monkeypatch.setattr(sitesweep.shutil, "rmtree", rmtree)

    assert prune_envs(envs, set(), 30, NOW + DAY) == [idle]
    assert not (envs / f".gone-{idle}").exists()


def test_a_trashed_env_never_regains_a_ready_file(tmp_path, monkeypatch):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    monkeypatch.setattr(
        sitesweep.shutil, "rmtree", lambda *_a, **_k: (_ for _ in ()).throw(OSError())
    )

    assert prune_envs(envs, set(), 30, NOW) == []

    assert not (envs / idle).exists()
    assert (envs / f".gone-{idle}" / "ready").exists()


def test_env_reused_before_the_lock_survives(tmp_path, monkeypatch):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    ready = envs / idle / "ready"
    try_lock = EnvStore._try_lock

    def launch_then_lock(lock):
        # A launch touches the env after the sweep judged it idle, before the lock.
        os.utime(ready, (NOW, NOW))
        return try_lock(lock)

    monkeypatch.setattr(sitesweep.EnvStore, "_try_lock", staticmethod(launch_then_lock))

    assert prune_envs(envs, set(), 30, NOW) == []
    assert ready.exists()


def test_env_whose_ready_vanished_before_the_lock_is_skipped(tmp_path, monkeypatch):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    try_lock = EnvStore._try_lock

    def remove_then_lock(lock):
        (envs / idle / "ready").unlink()
        return try_lock(lock)

    monkeypatch.setattr(sitesweep.EnvStore, "_try_lock", staticmethod(remove_then_lock))

    assert prune_envs(envs, set(), 30, NOW) == []
    assert (envs / idle).exists()


def _workdir(root: Path, name: str, size: int, age_days: float) -> Path:
    return sweep_support.workdir(root, name, now=NOW, size=size, age_days=age_days)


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
    from runner.plugin.pypsa_app_snapshot._client import FileRow
    from runner.plugin.pypsa_app_snapshot._materialise import _place, fetch_blob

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


def test_prune_workdirs_takes_explicit_candidates_only(tmp_path):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 90)
    inner = _workdir(team, "inner", 10, 90)
    sibling = _workdir(team, "notes", 10, 90)
    os.utime(team, (NOW - 90 * DAY, NOW - 90 * DAY))

    removed = prune_workdirs(root, [], 30, None, NOW + 100 * DAY, candidates=[inner])

    assert removed == ["team/inner"]
    assert not inner.exists()
    assert sibling.exists()


def test_prune_workdirs_removes_an_idle_candidate_with_an_idle_nested_one(tmp_path):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 60)
    inner = _workdir(team, "inner", 10, 90)
    os.utime(team, (NOW - 60 * DAY, NOW - 60 * DAY))

    removed = prune_workdirs(
        root, [], 30, None, NOW + 100 * DAY, candidates=[team, inner]
    )

    assert sorted(removed) == ["team", "team/inner"]
    assert not team.exists()


def test_prune_workdirs_keeps_an_enclosing_candidate_written_after_measuring(
    tmp_path, monkeypatch
):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 60)
    inner = _workdir(team, "inner", 10, 90)
    os.utime(team, (NOW - 60 * DAY, NOW - 60 * DAY))
    real = sitesweep._workdir_stats
    calls = []

    def write_after_the_scan(path, stamped=None):
        # Two calls measure the candidates; the next one is after the scan.
        calls.append(path)
        if len(calls) == 3:
            # A coarse filesystem clock would stamp the write with the measured time.
            measured_ns = math.ceil(real(team)[0] * 1e9) + 1000
            fs_clock_past(measured_ns, tmp_path / "probe")
            (team / "data").write_text("fresh")
        return real(path, stamped)

    monkeypatch.setattr(sitesweep, "_workdir_stats", write_after_the_scan)

    removed = prune_workdirs(
        root, [], 30, None, NOW + 100 * DAY, candidates=[team, inner]
    )

    assert removed == ["team/inner"]
    assert (team / "data").read_text() == "fresh"


def test_prune_workdirs_keeps_an_enclosing_candidate_written_during_a_removal(
    tmp_path, monkeypatch
):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 60)
    inner = _workdir(team, "inner", 10, 90)
    os.utime(team, (NOW - 60 * DAY, NOW - 60 * DAY))
    real = shutil.rmtree

    def write_then_remove(path, *args, **kwargs):
        if path == inner:
            measured_ns = math.ceil(sitesweep._workdir_stats(team)[0] * 1e9) + 1000
            fs_clock_past(measured_ns, tmp_path / "probe")
            (team / "data").write_text("fresh")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", write_then_remove)

    removed = prune_workdirs(
        root, [], 30, None, NOW + 100 * DAY, candidates=[team, inner]
    )

    assert removed == ["team/inner"]
    assert (team / "data").read_text() == "fresh"


def test_prune_workdirs_keeps_a_candidate_below_a_live_one(tmp_path):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 90)
    oldcopy = _workdir(team, "oldcopy", 10, 90)

    removed = prune_workdirs(
        root, [team], 30, None, NOW + 100 * DAY, candidates=[team, oldcopy]
    )

    assert removed == []
    assert oldcopy.exists()


def test_prune_workdirs_never_removes_a_workdir_holding_a_live_one(tmp_path):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 90)
    live = _workdir(team, "live", 10, 90)

    removed = prune_workdirs(root, [live], 30, None, NOW + 100 * DAY, candidates=[team])

    assert removed == []
    assert live.exists()


def test_prune_workdirs_skips_a_workdir_with_a_call_in_it(tmp_path):
    root = tmp_path / "wds"
    busy = _workdir(root, "busy", 10, 90)

    async def run():
        async with LEASES.call(busy.resolve()):
            return prune_workdirs(root, [], 30, None, NOW + 100 * DAY)

    assert asyncio.run(run()) == []
    assert busy.exists()
    assert prune_workdirs(root, [], 30, None, NOW + 100 * DAY) == ["busy"]


def test_a_call_waits_for_a_removal_in_progress(tmp_path):
    wd = tmp_path / "wd"
    wd.mkdir()
    assert LEASES.try_remove(wd.resolve())

    async def run():
        entered = asyncio.Event()

        async def call():
            async with LEASES.call(wd.resolve()):
                entered.set()

        task = asyncio.create_task(call())
        for _ in range(5):
            await asyncio.sleep(0)
        waited = not entered.is_set()
        LEASES.done_removing(wd.resolve())
        await asyncio.wait_for(task, 1)
        return waited, entered.is_set()

    assert asyncio.run(run()) == (True, True)


def test_job_started_after_the_scan_keeps_its_workdir(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    wd = root / "proj"
    wd.mkdir(parents=True)
    (wd / "data").write_bytes(b"x")
    stats = sitesweep._workdir_stats

    def stats_then_launch(path, stamped=None):
        result = stats(path, stamped)
        ctl = path / ".pypsa-app" / "runs" / "job-1"
        ctl.mkdir(parents=True)
        (ctl / "run.sh").write_text("#!/bin/sh\n")
        return result

    monkeypatch.setattr(sitesweep, "_workdir_stats", stats_then_launch)
    removed = prune_workdirs(root, [], 30, None, time.time() + 90 * DAY)

    assert (wd / ".pypsa-app" / "runs" / "job-1" / "run.sh").exists(), removed
