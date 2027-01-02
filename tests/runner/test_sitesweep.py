"""Site sweep: tier objects by idle days and cap, live links, envs and workdirs."""

from __future__ import annotations

import asyncio
import fcntl
import json
import math
import os
import resource
import shutil
import time
from typing import TYPE_CHECKING

import pytest

from runner import _sitesweep as sitesweep
from runner._sitesweep import (
    control_dirs,
    has_live_run,
    has_undelivered_proposal,
    live_job_ids,
    protected_digests,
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
    """Write `data` as an object directly, returning its digest."""
    return sweep_support.tier_blob(store.root, data).name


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


def _tier_link(store: DirectoryStore, link: Path, digest: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(store.root / "objects" / digest[:2] / digest)


def _control(workdir: Path, job_id: str, proposal: str | None = None) -> Path:
    control = workdir / ".pypsa-app" / "runs" / job_id
    control.mkdir(parents=True)
    if proposal is not None:
        (control / "proposal.json").write_text(proposal)
    return control


def _proposal(*, files: tuple[str, ...] = (), blobs: tuple[str, ...] = ()) -> str:
    return json.dumps(
        {"files": [{"hash": d} for d in files], "blobs": [{"hash": d} for d in blobs]}
    )


def test_protected_digests_reads_live_links_and_proposals(store, tmp_path):
    linked = _blob(store, b"linked")
    loose = _blob(store, b"loose")
    prop_file = _blob(store, b"pf")
    prop_blob = _blob(store, b"pb")
    live, idle = tmp_path / "live", tmp_path / "idle"
    _tier_link(store, live / "sub" / "f", linked)
    _tier_link(store, idle / "f", loose)
    _control(idle, "r1", _proposal(files=(prop_file,), blobs=(prop_blob,)))
    _control(idle, "r2")

    assert protected_digests([live, idle], [live]) == {linked, prop_file, prop_blob}


BROKEN_PROPOSALS = {
    "list": "[]",
    "null-files": '{"files": null}',
    "object-blobs": '{"blobs": {}}',
    "entry-not-object": '{"files": ["x"]}',
    "missing-hash": '{"files": [{}]}',
    "not-a-digest": '{"blobs": [{"hash": "../x"}]}',
    "invalid-json": "{",
    "deep-nesting": "[" * 200_000,
    "too-many-entries": json.dumps({"files": [{"hash": "ab" * 32}] * 100_001}),
    "oversized": None,
    "fifo": None,
    "not-utf-8": None,
}


@pytest.mark.parametrize("kind", BROKEN_PROPOSALS)
def test_a_broken_proposal_is_contained_to_its_workdir(store, tmp_path, caplog, kind):
    linked = {name: _blob(store, name.encode()) for name in ("a", "bad", "c")}
    proposed = {name: _blob(store, f"p-{name}".encode()) for name in ("a", "c")}
    workdirs = [tmp_path / name for name in linked]
    for name, digest in linked.items():
        _tier_link(store, tmp_path / name / "f", digest)
    for name, digest in proposed.items():
        _control(tmp_path / name, "r", _proposal(blobs=(digest,)))
    path = _control(tmp_path / "bad", "r") / "proposal.json"
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "oversized":
        path.write_bytes(b"{}".ljust(128 * 1024 * 1024 + 1))
    elif kind == "not-utf-8":
        path.write_bytes(b"\xff{}")
    else:
        path.write_text(BROKEN_PROPOSALS[kind])

    got = protected_digests(workdirs, [])

    assert got == {*proposed.values(), linked["bad"]}
    assert str(tmp_path / "bad") in caplog.text


def test_a_proposal_of_too_many_values_is_refused_unparsed(tmp_path, caplog):
    _control(tmp_path, "r", '{"files": [' + "[]," * 1_250_000 + "[]]}")

    assert protected_digests([tmp_path], []) == set()
    assert "values" in caplog.text


def test_a_proposal_outside_job_ids_is_ignored(store, tmp_path):
    wanted = _blob(store, b"wanted")
    other = _blob(store, b"other")
    work = tmp_path / "wd"
    _control(work, "r1", _proposal(blobs=(wanted,)))
    _control(work, "r2", _proposal(blobs=(other,)))
    _control(work, "r3", "[]")

    assert protected_digests([work], [], job_ids={"r1"}) == {wanted}


def test_live_workdir_links_and_proposal_blobs_survive_a_sweep(store, tmp_path):
    linked = _blob(store, b"linked")
    proposed = _blob(store, b"proposed")
    stale = _blob(store, b"stale")
    work = tmp_path / "wd"
    work.mkdir()
    (work / "f").symlink_to(store.root / "objects" / linked[:2] / linked)
    _control(work, "r", _proposal(blobs=(proposed,)))
    for d in (linked, proposed, stale):
        _use(store.root, d, NOW - 90 * DAY)

    sweep(
        store.root,
        cap_bytes=0,
        idle_days=1,
        protect=protected_digests([work], [work]),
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
        lambda p: (
            GuestStat(1000, 1000, 0o120777)
            if os.path.samefile(p, out)  # noqa: PTH121 takes an fd
            else None
        ),
    )
    assert guest_symlink_target(out) == str(blob)

    work = tmp_path / "wd"
    assert digest in protected_digests([work], [work])


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_subtree_keeps_the_links_that_can_be_read(
    store, tmp_path, caplog
):
    readable = _blob(store, b"readable")
    behind = _blob(store, b"behind")
    work = tmp_path / "wd"
    _tier_link(store, work / "data" / "f", readable)
    for name in ("one", "two"):
        _tier_link(store, work / name / "f", behind)
        (work / name).chmod(0)
    try:
        assert protected_digests([work], [work]) == {readable}
    finally:
        for name in ("one", "two"):
            (work / name).chmod(0o755)
    assert [str(work) in r.getMessage() for r in caplog.records] == [True]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
@pytest.mark.parametrize(
    ("locked", "mode"),
    [(".pypsa-app/runs", 0), (".pypsa-app/runs/r", 0), (".pypsa-app/runs", 0o444)],
    ids=["unlistable-runs", "unsearchable-control", "unsearchable-runs"],
)
def test_unreadable_run_state_protects_the_workdirs_links(
    store, tmp_path, caplog, locked, mode
):
    linked = _blob(store, b"linked")
    work = tmp_path / "wd"
    _tier_link(store, work / "f", linked)
    _control(work, "r", "{}")
    (work / locked).chmod(mode)
    try:
        assert protected_digests([work], []) == {linked}
        assert has_live_run(work)
        assert has_undelivered_proposal(work)
        live_job_ids([work])
    finally:
        (work / locked).chmod(0o755)
    assert str(work) in caplog.text


@pytest.mark.parametrize(
    ("content", "live"),
    [(b"0\n", False), (b"\xff\xfe", False), (b" \n", True), (b"0" * 65, True)],
    ids=["code", "not-utf-8", "blank", "huge"],
)
def test_an_exit_file_is_read_as_bytes_up_to_a_limit(tmp_path, content, live):
    work = tmp_path / "wd"
    (_control(work, "r") / "exitcode").write_bytes(content)

    assert has_live_run(work) is live
    assert live_job_ids([work]) == ({"r"} if live else set())


def test_live_job_ids_names_the_runs_without_an_exit(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    (_control(first, "done") / "exitcode").write_text("1")
    _control(first, "running")
    os.mkfifo(_control(second, "odd") / "exitcode")

    got = live_job_ids([first, second, tmp_path / "absent"])

    assert got == {"running", "odd"}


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


def test_a_use_during_the_pass_inside_the_throttle_keeps_the_object(
    store, at_checkpoint
):
    digest = _blob(store, b"blob")
    started = NOW
    # Used a minute before the pass, so the next stamp is throttled.
    touch_use(store.root, digest, now=started - 60)
    at_checkpoint(
        "runner.sitesweep.object_rechecking",
        lambda: touch_use(store.root, digest, now=started + 1),
    )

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


def test_an_unreadable_use_record_keeps_its_object(store):
    digest = _blob(store, b"blob")
    obj = store.root / "objects" / digest[:2] / digest
    fs_clock_past(obj.stat().st_ctime_ns, store.root / "probe")
    # A file where the shard belongs, too young to be swept with the idle object.
    shard = _file(store.root, f"uses/{digest[:2]}")
    between = (obj.stat().st_ctime + shard.stat().st_ctime) / 2

    result = sweep(
        store.root, cap_bytes=None, idle_days=1, protect=(), now=between + DAY
    )

    assert result.deleted == []
    assert _exists(store, digest)


def test_a_proposal_written_after_the_victim_list_keeps_its_blobs(store, tmp_path):
    proposed = _blob(store, b"proposed")
    other = _blob(store, b"other")
    for d in (proposed, other):
        _use(store.root, d, NOW - 90 * DAY)
    work = tmp_path / "wd"
    calls: list[int] = []

    def rescan() -> set[str]:
        calls.append(1)
        _control(work, "r", _proposal(blobs=(proposed,)))
        return protected_digests([work], [])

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


def test_env_taken_after_the_locked_check_is_restored_not_removed(
    tmp_path, at_checkpoint
):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    ready = envs / idle / "ready"
    # A launch reuses the env right after the locked stat.
    at_checkpoint(
        "runner.sitesweep.env_age_rechecked", lambda: os.utime(ready, (NOW, NOW))
    )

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


def test_env_reused_before_the_lock_survives(tmp_path, at_checkpoint):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    ready = envs / idle / "ready"
    # A launch touches the env after the sweep judged it idle, before the lock.
    at_checkpoint("runner.sitesweep.env_locking", lambda: os.utime(ready, (NOW, NOW)))

    assert prune_envs(envs, set(), 30, NOW) == []
    assert ready.exists()


def test_env_whose_ready_vanished_before_the_lock_is_skipped(tmp_path, at_checkpoint):
    envs = tmp_path / "envs"
    idle = _env(envs, "b", 90)
    at_checkpoint("runner.sitesweep.env_locking", (envs / idle / "ready").unlink)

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
    tmp_path, at_checkpoint
):
    root = tmp_path / "wds"
    team = _workdir(root, "team", 10, 60)
    inner = _workdir(team, "inner", 10, 90)
    os.utime(team, (NOW - 60 * DAY, NOW - 60 * DAY))

    def write_after_the_scan() -> None:
        # A coarse filesystem clock would stamp the write with the measured time.
        measured_ns = math.ceil(sitesweep._workdir_stats(team)[0] * 1e9) + 1000
        fs_clock_past(measured_ns, tmp_path / "probe")
        (team / "data").write_text("fresh")

    at_checkpoint("runner.sitesweep.workdir_rechecking", write_after_the_scan)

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


def test_job_started_after_the_scan_keeps_its_workdir(tmp_path, at_checkpoint):
    root = tmp_path / "projects"
    wd = root / "proj"
    wd.mkdir(parents=True)
    (wd / "data").write_bytes(b"x")

    def launch() -> None:
        ctl = wd / ".pypsa-app" / "runs" / "job-1"
        ctl.mkdir(parents=True)
        (ctl / "run.sh").write_text("#!/bin/sh\n")

    at_checkpoint("runner.sitesweep.workdir_measured", launch)
    removed = prune_workdirs(root, [], 30, None, time.time() + 90 * DAY)

    assert (wd / ".pypsa-app" / "runs" / "job-1" / "run.sh").exists(), removed


def test_a_use_record_from_the_future_does_not_pin(store):
    digest = _blob(store, b"pinned")
    _use(store.root, digest, NOW + 365 * DAY)

    result = sweep(store.root, cap_bytes=None, idle_days=1, protect=set(), now=NOW)

    assert result.deleted == [digest]


def test_touch_use_rewrites_a_record_from_the_future(tmp_path):
    d = "ab" * 32
    touch_use(tmp_path, d, now=NOW)
    touch_use(tmp_path, d, now=NOW - DAY)
    assert use_record(tmp_path, d).stat().st_mtime == NOW - DAY


def _file(root: Path, name: str, size: int = 10) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _on_disk(*paths: Path) -> int:
    return sum(p.stat().st_blocks * 512 for p in paths)


STRAYS = (
    "tmp/scratch",
    "storage/dead-job/pypsa-app/out.nc",
    "index/key.nc",
    "index/key/rel/path",
    "unknown",
    "unknown-dir/a/b",
    "objects/not-a-digest",
    "objects/.put-abc.tmp",
    "objects/ab/short",
    f"objects/cd/{'ab' * 32}",
    f"objects/ab/{'ab' * 32}.partial",
    f"uses/ab/{'ab' * 32}",
    "uses/junk",
)


def test_idle_strays_go_wherever_they_are(store, tmp_path):
    kept = _blob(store, b"kept")
    _use(store.root, kept, NOW)
    strays = [_file(store.root, name) for name in STRAYS]
    link = store.root / "storage" / "dead-job" / "link"
    link.symlink_to(tmp_path)

    result = sweep(store.root, cap_bytes=None, idle_days=30, protect=set(), now=NOW)

    assert [p for p in [*strays, link] if p.is_symlink() or p.exists()] == []
    assert result.strays_deleted == len(STRAYS) + 1
    assert result.deleted == []
    assert result.kept_bytes == len(b"kept")
    assert _exists(store, kept)
    assert use_record(store.root, kept).exists()
    assert not (store.root / "storage" / "dead-job").exists()
    assert not (store.root / "unknown-dir" / "a").exists()
    assert (store.root / "storage").is_dir()


def test_fresh_strays_stay_and_count_towards_the_cap(store):
    strays = [_file(store.root, name) for name in STRAYS]

    result = sweep(
        store.root, cap_bytes=0, idle_days=30, protect=set(), now=time.time()
    )

    assert all(p.exists() for p in strays)
    assert result.strays_deleted == 0
    assert result.kept_bytes == _on_disk(*strays)


def test_a_live_jobs_storage_and_a_held_partial_are_left_alone(store):
    live = _file(store.root, "storage/live-job/pypsa-app/out.nc")
    empty = store.root / "storage" / "live-job" / "empty"
    empty.mkdir()
    dead = _file(store.root, "storage/dead-job/out.nc")
    digest = "ab" * 32
    with store.begin(digest):
        result = sweep(
            store.root,
            cap_bytes=0,
            idle_days=1,
            protect=set(),
            now=NOW,
            live_jobs={"live-job"},
        )
        assert (store.root / "objects" / "ab" / f"{digest}.partial").exists()

    assert live.exists()
    assert empty.is_dir()
    assert not dead.exists()
    assert result.kept_bytes == _on_disk(live)


def test_over_the_cap_old_strays_go_before_objects(store):
    blob = _blob(store, b"x" * 10)
    stray = _file(store.root, "storage/dead-job/out.nc", size=100)
    later = time.time() + 2 * DAY

    result = sweep(store.root, cap_bytes=10, idle_days=30, protect=set(), now=later)

    assert not stray.exists()
    assert result.deleted == []
    assert _exists(store, blob)
    assert result.kept_bytes == 10


def test_over_the_cap_a_days_scratch_is_not_deleted_before_objects(store):
    blob = _blob(store, b"x" * 10)
    stray = _file(store.root, "storage/dead-job/out.nc", size=100)
    later = time.time() + 2 * TOUCH_INTERVAL_S

    result = sweep(store.root, cap_bytes=10, idle_days=30, protect=set(), now=later)

    assert stray.exists()
    assert result.deleted == [blob]


def test_data_in_a_use_record_counts_and_goes_once_idle(store):
    digest = _blob(store, b"used")
    record = _file(store.root, f"uses/{digest[:2]}/{digest}", size=1000)
    size = _on_disk(record)

    fresh = sweep(
        store.root, cap_bytes=None, idle_days=30, protect={digest}, now=time.time()
    )
    assert fresh.kept_bytes == len(b"used") + size

    sweep(store.root, cap_bytes=None, idle_days=30, protect={digest}, now=NOW)
    assert not record.exists()
    assert _exists(store, digest)


def _entry_tree(store: DirectoryStore) -> tuple[Path, Path]:
    """The two pointers of a cached directory, the second with the later ctime."""
    first = _file(store.root, "index/key/a.csv")
    fs_clock_past(first.stat().st_ctime_ns, store.root / "probe")
    return first, _file(store.root, "index/key/sub/b.csv")


def test_a_cached_directory_goes_by_its_newest_pointer(store):
    first, second = _entry_tree(store)
    between = (first.stat().st_ctime + second.stat().st_ctime) / 2

    sweep(store.root, cap_bytes=0, idle_days=1, protect=(), now=between + DAY)
    assert first.exists()
    assert second.exists()

    sweep(store.root, cap_bytes=0, idle_days=1, protect=(), now=NOW)
    assert list((store.root / "index").iterdir()) == []


def test_over_the_cap_a_cached_directory_goes_whole(store):
    _entry_tree(store)
    sweep(
        store.root,
        cap_bytes=1,
        idle_days=30,
        protect=(),
        now=time.time() + 2 * DAY,
    )

    assert list((store.root / "index").iterdir()) == []


def test_a_cached_directory_leaves_its_key_before_it_is_deleted(store, at_checkpoint):
    pointers = _entry_tree(store)
    seen: list[bool] = []
    at_checkpoint(
        "runner.sitesweep.entry_renamed",
        lambda: seen.append((store.root / "index" / "key").exists()),
    )

    sweep(store.root, cap_bytes=None, idle_days=1, protect=(), now=NOW)

    assert seen == [False]
    assert not any(p.exists() for p in pointers)


def _outside(tmp_path: Path, *names: str) -> list[Path]:
    return [_file(tmp_path / "outside", name) for name in names]


def test_a_directory_swapped_for_a_symlink_mid_walk_deletes_nothing_outside(
    store, tmp_path, at_checkpoint
):
    _file(store.root, "storage/dead-job/out.nc")
    (outside,) = _outside(tmp_path, "out.nc")

    def swap() -> None:
        job = store.root / "storage" / "dead-job"
        job.rename(tmp_path / "moved")
        job.symlink_to(outside.parent)

    at_checkpoint("runner.sitesweep.stray_deleting", swap)

    sweep(store.root, cap_bytes=None, idle_days=1, protect=set(), now=NOW)

    assert outside.exists()
    assert not (tmp_path / "moved" / "out.nc").exists()


def test_an_object_shard_swapped_for_a_symlink_deletes_nothing_outside(
    store, tmp_path, at_checkpoint
):
    digest = _blob(store, b"blob")
    (outside,) = _outside(tmp_path, digest)
    os.utime(outside, (0, 0))

    def swap() -> None:
        shard = store.root / "objects" / digest[:2]
        shard.rename(tmp_path / "moved")
        shard.symlink_to(outside.parent)

    at_checkpoint("runner.sitesweep.object_rechecking", swap)

    result = sweep(
        store.root,
        cap_bytes=0,
        idle_days=None,
        protect=set(),
        now=time.time() + 2 * TOUCH_INTERVAL_S,
    )

    assert outside.exists()
    assert result.deleted == []


def test_a_symlinked_object_shard_is_a_stray_not_a_listing(store, tmp_path):
    digest = "ab" * 32
    (outside,) = _outside(tmp_path, digest)
    (store.root / "objects").mkdir(parents=True)
    (store.root / "objects" / "ab").symlink_to(outside.parent)

    result = sweep(store.root, cap_bytes=0, idle_days=1, protect=set(), now=NOW)

    assert outside.exists()
    assert result.deleted == []
    assert result.strays_deleted == 1


def test_a_failing_stray_walk_still_sweeps_objects(store, monkeypatch, caplog):
    digest = _blob(store, b"blob")

    def boom(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    # Only the stray walk lists with it: pathlib lists with `scandir`.
    monkeypatch.setattr(sitesweep.os, "listdir", boom)

    result = sweep(store.root, cap_bytes=None, idle_days=1, protect=set(), now=NOW)

    assert result.deleted == [digest]
    assert "stray" in caplog.text


def test_a_stray_that_cannot_be_unlinked_counts_towards_the_cap(
    store, monkeypatch, caplog
):
    stray = _file(store.root, "tmp/locked/out.nc", size=1000)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(sitesweep.os, "unlink", refuse)
    result = sweep(
        store.root,
        cap_bytes=0,
        idle_days=1,
        protect=set(),
        now=time.time() + 2 * DAY,
    )

    assert stray.exists()
    assert result.strays_deleted == 0
    assert result.kept_bytes == _on_disk(stray)
    assert "stray" in caplog.text


@pytest.mark.parametrize("mode", [0o555, 0], ids=["read-only", "no-access"])
def test_a_stray_in_a_directory_a_run_locked_goes(store, mode):
    stray = _file(store.root, "tmp/locked/out.nc")
    stray.parent.chmod(mode)

    result = sweep(store.root, cap_bytes=None, idle_days=1, protect=(), now=NOW)

    assert result.strays_deleted == 1
    assert list((store.root / "tmp").iterdir()) == []


@pytest.mark.parametrize("mode", [0o444, 0], ids=["read-only", "no-access"])
def test_a_partial_a_run_locked_goes_and_evicts_no_object(store, mode):
    blob = _blob(store, b"x" * 10)
    marker = _file(store.root, f"objects/ab/{'ab' * 32}.partial", size=10**6)
    marker.chmod(mode)
    later = time.time() + 2 * DAY

    sweep(store.root, cap_bytes=10**5, idle_days=None, protect=(), now=later)

    assert not marker.exists()
    assert _exists(store, blob)


@pytest.mark.parametrize("mode", [0o444, 0], ids=["read-only", "no-access"])
def test_a_fresh_partial_a_run_locked_does_not_hold_its_object(store, mode):
    blob = _blob(store, b"x" * 10)
    _file(store.root, f"objects/{blob[:2]}/{blob}.partial").chmod(mode)
    later = time.time() + 2 * TOUCH_INTERVAL_S

    sweep(store.root, cap_bytes=0, idle_days=None, protect=(), now=later)

    assert not _exists(store, blob)


def test_a_sparse_stray_evicts_no_object(store):
    blob = _blob(store, b"x" * 10)
    with _file(store.root, "tmp/sparse", size=0).open("wb") as file:
        file.truncate(10**12)
    later = time.time() + 2 * TOUCH_INTERVAL_S

    sweep(store.root, cap_bytes=10**6, idle_days=30, protect=(), now=later)

    assert _exists(store, blob)


def test_an_object_with_links_in_scratch_counts_once(store):
    data = b"x" * 10_000
    blob = _blob(store, data)
    obj = store.root / "objects" / blob[:2] / blob
    (store.root / "tmp").mkdir()
    for i in range(5):
        (store.root / "tmp" / str(i)).hardlink_to(obj)
    later = time.time() + 2 * TOUCH_INTERVAL_S

    result = sweep(store.root, cap_bytes=len(data), idle_days=30, protect=(), now=later)

    assert _exists(store, blob)
    assert result.kept_bytes == len(data)


def test_a_stray_with_several_links_frees_its_bytes_with_the_last(store):
    first = _file(store.root, "tmp/a/one", size=10_000)
    (store.root / "tmp/a/two").hardlink_to(first)

    result = sweep(
        store.root,
        cap_bytes=_on_disk(first) // 2,
        idle_days=30,
        protect=(),
        now=time.time() + 2 * DAY,
    )

    assert result.strays_deleted == 2
    assert result.kept_bytes == 0


def _chain(top: Path, depth: int) -> None:
    """Make `depth` directories below `top` with one file at the bottom."""
    top.mkdir(parents=True)
    fd = os.open(top, os.O_RDONLY)
    for _ in range(depth):
        os.mkdir("d", dir_fd=fd)
        below = os.open("d", os.O_RDONLY, dir_fd=fd)
        os.close(fd)
        fd = below
    os.close(os.open("out.nc", os.O_CREAT | os.O_WRONLY, dir_fd=fd))
    os.close(fd)


def test_a_chain_deeper_than_the_open_file_limit_is_cleared(store, caplog):
    # Also deeper than Python's recursion limit.
    _chain(store.root / "tmp" / "deep", 1200)
    probe = os.open(os.devnull, os.O_RDONLY)
    os.close(probe)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (probe + 16, hard))
    try:
        result = sweep(
            store.root,
            cap_bytes=None,
            idle_days=1,
            protect=set(),
            now=time.time() + 2 * DAY,
        )
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))

    assert result.strays_deleted == 1
    assert not (store.root / "tmp" / "deep").exists()
    assert "stray" not in caplog.text


def test_a_directory_moved_mid_walk_is_abandoned_and_the_walk_goes_on(
    store, tmp_path, at_checkpoint, caplog
):
    # The walk is bottom-up, so the deeper file is the first it deletes.
    deeper = _file(store.root, "tmp/a/b/out.nc")
    above = _file(store.root, "tmp/a/out.nc")
    # Where `..` leads after the move.
    (bystander,) = _outside(tmp_path, "out.nc")
    moved = bystander.parent / "b"
    at_checkpoint(
        "runner.sitesweep.stray_deleting", lambda: deeper.parent.rename(moved)
    )

    result = sweep(
        store.root,
        cap_bytes=None,
        idle_days=1,
        protect=set(),
        now=time.time() + 2 * DAY,
    )

    assert not above.exists()
    assert bystander.exists()
    assert result.strays_deleted == 2
    assert "moved" in caplog.text
