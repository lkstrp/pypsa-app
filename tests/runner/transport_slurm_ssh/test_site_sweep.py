"""The z3 site sweep script, run with `sh` over a temporary remote root."""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import TYPE_CHECKING

import pytest

from runner._transports.site_sweep import parse_report, plan_text, sweep_command
from tests.runner.helpers import write_executable
from tests.runner.transport_slurm_ssh.helpers import OTHER_PROJECT, PROJECT
from tests.support.sweep import sha, tier_blob
from tests.support.waiting import fs_clock_past

if TYPE_CHECKING:
    from pathlib import Path

    from runner._transports.site_sweep import SweepReport


def _find_has_printf() -> bool:
    """The login node's GNU `find`; BSD `find` has no `-printf`."""
    probe = subprocess.run(
        ["find", ".", "-maxdepth", "0", "-printf", ""],
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


pytestmark = pytest.mark.skipif(
    not _find_has_printf(), reason="find lacks -printf, a GNU findutils feature"
)

IDLE_DAYS = 7
LATER = int(time.time()) + 30 * 86400
LOCK_HASH = "e" * 64
KEEP_HASH = "f" * 64


def _run(
    root: Path,
    *,
    mirrors: list[str] | None = None,
    keep_envs: list[str] | None = None,
    cap: int | None = None,
    idle: int = IDLE_DAYS,
    now: int = LATER,
    budget: int = 30,
    shims: Path | None = None,
) -> SweepReport:
    """Run the script; `shims` is a directory of fake tools put first on the PATH."""
    plan = root / ".sweep-plan"
    plan.write_text(plan_text(mirrors or [], keep_envs or []))
    command = sweep_command(
        str(root), str(plan), budget=budget, cap_bytes=cap, idle_days=idle, now=now
    )
    env = None
    if shims is not None:
        env = {**os.environ, "PATH": f"{shims}:{os.environ['PATH']}"}
    out = subprocess.run(
        command,
        shell=True,
        capture_output=True,
        text=True,
        check=budget >= 30,  # a budget cut ends the script with timeout's 124
        env=env,
    )
    return parse_report(out.stdout)


def _shim(directory: Path, name: str, body: str) -> Path:
    """A fake `name` in `directory` running `body` (it can `exec` the real tool)."""
    write_executable(directory, name, f"#!/bin/sh\n{body}\n")
    return directory


def _env(root: Path, digest: str) -> Path:
    env = root / "envs" / digest
    env.mkdir(parents=True)
    (env / "ready").write_text(digest)
    return env


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "remote"
    path.mkdir()
    return path


def test_a_stale_mirror_is_pruned_and_a_live_one_kept(root: Path) -> None:
    stale = root / PROJECT
    live = root / OTHER_PROJECT
    for m in (stale, live):
        (m / "results").mkdir(parents=True)
        (m / "results/a.nc").write_text("x")

    report = _run(root, mirrors=[str(live)])

    assert not stale.exists()
    assert live.is_dir()
    assert report.mirrors == 1


def test_a_mirror_with_a_live_run_or_undelivered_proposal_is_kept(root: Path) -> None:
    running = root / PROJECT
    proposed = root / OTHER_PROJECT
    (running / ".pypsa-app/runs/r1").mkdir(parents=True)
    (proposed / ".pypsa-app/runs/r1").mkdir(parents=True)
    (proposed / ".pypsa-app/runs/r1/exitcode").write_text("0")
    (proposed / ".pypsa-app/runs/r1/proposal.json").write_text("{}")

    _run(root)

    assert running.is_dir()
    assert proposed.is_dir()


def test_a_recent_mirror_is_kept(root: Path) -> None:
    mirror = root / PROJECT
    mirror.mkdir()

    _run(root, now=int(time.time()))

    assert mirror.is_dir()


def test_an_idle_mirror_is_pruned_and_a_planned_one_kept(
    root: Path,
) -> None:
    idle = root / PROJECT
    undelivered = root / OTHER_PROJECT
    for m in (idle, undelivered):
        (m / ".pypsa-app/runs/r1").mkdir(parents=True)
        (m / ".pypsa-app/runs/r1/exitcode").write_text("0")

    report = _run(root, mirrors=[str(undelivered)])

    assert not idle.exists()
    assert undelivered.is_dir()
    assert report.mirrors == 1


def test_a_busy_mirror_the_plan_lacks_keeps_its_links(root: Path) -> None:
    mirror = root / PROJECT
    (mirror / ".pypsa-app/runs/r1").mkdir(parents=True)
    linked = tier_blob(root / ".cache", b"linked")
    (mirror / "in.nc").symlink_to(linked)

    _run(root)

    assert mirror.is_dir()
    assert linked.exists()


def test_idle_blobs_go_and_a_proposal_named_blob_survives(root: Path) -> None:
    idle = tier_blob(root / ".cache", b"idle")
    named = tier_blob(root / ".cache", b"proposed")
    control = root / "stale-cccccccc/.pypsa-app/runs/r1"
    control.mkdir(parents=True)
    (control / "proposal.json").write_text(
        json.dumps({"files": [{"path": "a", "hash": sha(b"proposed")}]})
    )

    report = _run(root)

    assert not idle.exists()
    assert named.exists()
    assert report.objects == 1


def test_a_delivered_proposal_no_longer_protects(root: Path) -> None:
    named = tier_blob(root / ".cache", b"proposed")
    control = root / "stale-cccccccc/.pypsa-app/runs/r1"
    control.mkdir(parents=True)
    (control / "proposal.json").write_text(
        json.dumps({"files": [{"hash": sha(b"proposed")}]})
    )
    (control / "delivered.json").write_text("{}")

    _run(root)

    assert not named.exists()


def test_a_blob_linked_from_a_live_mirror_survives(root: Path) -> None:
    mirror = root / OTHER_PROJECT
    mirror.mkdir()
    linked = tier_blob(root / ".cache", b"linked")
    (mirror / "a.nc").symlink_to(linked)
    other = tier_blob(root / ".cache", b"other")

    _run(root, mirrors=[str(mirror)])

    assert linked.exists()
    assert not other.exists()


def test_a_blob_behind_an_engine_pointer_of_a_live_mirror_survives(root: Path) -> None:
    mirror = root / OTHER_PROJECT
    mirror.mkdir()
    blob = tier_blob(root / ".cache", b"cached")
    engine = root / ".cache/output-cache/key.nc"
    engine.parent.mkdir(parents=True)
    os.link(blob, engine)
    pointer = root / ".cache/index/key.nc"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(f"{sha(b'cached')} 6\n")
    (mirror / "a.nc").symlink_to(engine)

    _run(root, mirrors=[str(mirror)])

    assert blob.exists()
    assert engine.exists()


def test_a_deleted_blob_takes_its_pointer_and_engine_file(root: Path) -> None:
    blob = tier_blob(root / ".cache", b"cached")
    engine = root / ".cache/output-cache/key.nc"
    engine.parent.mkdir(parents=True)
    os.link(blob, engine)
    pointer = root / ".cache/index/key.nc"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(f"{sha(b'cached')} 6\n")

    _run(root)

    assert not blob.exists()
    assert not engine.exists()
    assert not pointer.exists()


def test_a_use_record_keeps_a_blob_past_its_ctime(root: Path) -> None:
    blob = tier_blob(root / ".cache", b"used")
    record = root / ".cache/uses" / blob.parent.name / blob.name
    record.parent.mkdir(parents=True)
    record.touch()
    os.utime(record, (LATER, LATER))

    _run(root, now=LATER + 86400)

    assert blob.exists()


def test_the_cap_evicts_the_least_recently_used_first(root: Path) -> None:
    old = tier_blob(root / ".cache", b"o" * 100)
    new = tier_blob(root / ".cache", b"n" * 100)
    for blob, when in ((old, LATER - 2000), (new, LATER - 1000)):
        record = root / ".cache/uses" / blob.parent.name / blob.name
        record.parent.mkdir(parents=True, exist_ok=True)
        record.touch()
        os.utime(record, (when, when))
    # Both ctimes are now(), so the records decide only once now sits past them.
    now = int(time.time())
    for blob, when in ((old, now + 10_000), (new, now + 20_000)):
        record = root / ".cache/uses" / blob.parent.name / blob.name
        os.utime(record, (when, when))

    # The pass starts well after both uses, outside the one-hour use window.
    report = _run(root, cap=150, idle=IDLE_DAYS, now=now + 30_000)

    assert not old.exists()
    assert new.exists()
    assert report.kept_bytes == 100


def test_an_unreferenced_idle_env_is_dropped(root: Path) -> None:
    gone = _env(root, LOCK_HASH)
    kept = _env(root, KEEP_HASH)

    report = _run(root, keep_envs=[KEEP_HASH])

    assert not gone.exists()
    assert kept.is_dir()
    assert report.envs == 1


def test_an_env_with_a_held_lock_is_kept(root: Path) -> None:
    locked = _env(root, "d" * 64)
    (root / "envs" / f"{'d' * 64}.lock").mkdir()

    _run(root, keep_envs=[])

    assert locked.is_dir()
    assert (root / "envs" / f"{'d' * 64}.lock").is_dir()


def test_a_missing_plan_file_skips(root: Path) -> None:
    command = sweep_command(
        str(root), str(root / "nope"), budget=30, cap_bytes=None, idle_days=1, now=LATER
    )

    out = subprocess.run(
        command, shell=True, capture_output=True, text=True, check=True
    )

    assert parse_report(out.stdout).skip_reason == "no plan file"


@pytest.mark.parametrize("suffix", ["", "/"], ids=["plain", "trailing-slash"])
async def test_the_transport_sweep_keeps_the_mirror_of_a_live_project(
    make_transport, remote_root: Path, suffix: str
) -> None:
    transport = make_transport(project=None, remote_root=f"{remote_root}{suffix}")
    live = await transport.mirror_of(PROJECT)
    for name in (PROJECT, OTHER_PROJECT):
        (remote_root / name).mkdir()

    report = await transport.sweep(
        [live], [], 30, idle_days=1, now=int(time.time()) + 2 * 86400
    )

    assert (remote_root / PROJECT).is_dir()
    assert not (remote_root / OTHER_PROJECT).exists()
    assert report.skip_reason is None
    assert (remote_root / ".cache/sweep-plan").read_text().startswith(f"M {live}\n")


async def test_the_transport_sweep_runs_the_script_at_the_clock_it_is_given(
    make_transport, remote_root: Path
) -> None:
    mirror = remote_root / OTHER_PROJECT
    mirror.mkdir(parents=True)
    transport = make_transport()

    await transport.sweep([], [], 30, idle_days=1)
    assert mirror.is_dir(), "fresh at the default clock"

    # The script judges idleness by the newest mtime or ctime, which a test cannot
    # age, so the clock it is given moves past the cutoff instead.
    await transport.sweep([], [], 30, idle_days=1, now=int(time.time()) + 2 * 86400)
    assert not mirror.exists(), "idle at the given clock"


def test_a_deleted_blob_drops_its_whole_directory_cache_entry(root: Path) -> None:
    gone = tier_blob(root / ".cache", b"first")
    sibling = tier_blob(root / ".cache", b"second")
    for i, blob in enumerate((gone, sibling)):
        engine = root / f".cache/output-cache/key/f{i}.nc"
        engine.parent.mkdir(parents=True, exist_ok=True)
        os.link(blob, engine)
        pointer = root / f".cache/index/key/f{i}.nc"
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text(f"{blob.name} 5\n")
    # Only the first file's blob is idle, the sibling has a newer use record.
    record = root / ".cache/uses" / sibling.parent.name / sibling.name
    record.parent.mkdir(parents=True, exist_ok=True)
    record.touch()
    os.utime(record, (LATER, LATER))

    _run(root)

    assert not gone.exists()
    assert not (root / ".cache/output-cache/key").exists()
    assert not (root / ".cache/index/key").exists()


def test_the_cap_counts_only_what_was_really_deleted(root: Path) -> None:
    skipped = tier_blob(root / ".cache", b"s" * 100)
    (skipped.parent / f"{skipped.name}.partial").touch()
    lru = tier_blob(root / ".cache", b"l" * 100)
    now = int(time.time())
    for blob, when in ((skipped, now), (lru, now + 86400)):
        record = root / ".cache/uses" / blob.parent.name / blob.name
        record.parent.mkdir(parents=True, exist_ok=True)
        record.touch()
        os.utime(record, (when, when))

    # `skipped` is idle (1.5 days) but its `.partial` stops the delete, so the cap must go on
    # to evict `lru`: 200 bytes stay over a 150 cap.
    report = _run(root, cap=150, idle=1, now=now + 129600)

    assert skipped.exists()
    assert not lru.exists()
    assert report.kept_bytes == 100


def test_a_live_run_missing_from_the_plan_keeps_its_input_blob(root: Path) -> None:
    mirror = root / PROJECT
    (mirror / ".pypsa-app/runs/r1").mkdir(parents=True)
    linked = tier_blob(root / ".cache", b"input")
    (mirror / "in.nc").symlink_to(linked)

    _run(root)

    assert linked.exists()
    assert mirror.is_dir()


def test_an_undelivered_proposal_mirror_missing_from_the_plan_keeps_its_links(
    root: Path,
) -> None:
    mirror = root / PROJECT
    control = mirror / ".pypsa-app/runs/r1"
    control.mkdir(parents=True)
    (control / "exitcode").write_text("0")
    (control / "proposal.json").write_text("{}")
    linked = tier_blob(root / ".cache", b"input")
    (mirror / "in.nc").symlink_to(linked)

    _run(root)

    assert linked.exists()


def test_an_unreadable_mirror_skips_the_blob_pass(root: Path, tmp_path: Path) -> None:
    mirror = root / OTHER_PROJECT
    mirror.mkdir()
    linked = tier_blob(root / ".cache", b"linked")
    (mirror / "a.nc").symlink_to(linked)
    # `find` exits non-zero as it does on a directory it cannot read (root reads all).
    shims = _shim(
        tmp_path / "shims",
        "find",
        'case "$*" in *"-type l"*) /usr/bin/find "$@"; exit 1 ;; esac\n'
        'exec /usr/bin/find "$@"',
    )

    report = _run(root, mirrors=[str(mirror)], shims=shims)

    assert linked.exists()
    assert report.objects == 0
    assert report.skip_reason == "unreadable mirror"


def test_a_directory_vanishing_from_a_busy_mirror_keeps_the_blob_pass(
    root: Path, tmp_path: Path
) -> None:
    mirror = root / OTHER_PROJECT
    mirror.mkdir()
    linked = tier_blob(root / ".cache", b"linked")
    (mirror / "a.nc").symlink_to(linked)
    idle = tier_blob(root / ".cache", b"idle")
    # Without -ignore_readdir_race, `find` exits non-zero on a directory removed
    # under it, as a running job does.
    shims = _shim(
        tmp_path / "shims",
        "find",
        'case "$*" in *"-ignore_readdir_race"*) ;; *"-type l"*) exit 1 ;; esac\n'
        'exec /usr/bin/find "$@"',
    )

    report = _run(root, mirrors=[str(mirror)], shims=shims)

    assert report.skip_reason != "unreadable mirror"
    assert linked.exists()
    assert not idle.exists()


def test_a_blob_used_within_the_touch_interval_survives_the_cap(root: Path) -> None:
    blob = tier_blob(root / ".cache", b"used")
    record = root / ".cache/uses" / blob.parent.name / blob.name
    record.parent.mkdir(parents=True)
    record.touch()
    now = int(time.time()) + 5
    os.utime(record, (now - 1800, now - 1800))

    report = _run(root, cap=1, now=now)

    assert blob.exists()
    assert report.objects == 0


def test_a_blob_unused_for_over_the_touch_interval_goes_under_the_cap(
    root: Path,
) -> None:
    blob = tier_blob(root / ".cache", b"used")
    record = root / ".cache/uses" / blob.parent.name / blob.name
    record.parent.mkdir(parents=True)
    record.touch()
    now = int(time.time()) + 5
    os.utime(record, (now - 7200, now - 7200))

    _run(root, cap=1, now=now)

    assert not blob.exists()


def test_blob_of_a_proposal_written_mid_sweep_survives(
    root: Path, tmp_path: Path
) -> None:
    mirror = root / PROJECT
    control = mirror / ".pypsa-app/runs/j1"
    control.mkdir(parents=True)
    out = mirror / "out.nc"
    out.write_bytes(b"payload\n")
    digest = sha(b"payload\n")
    blob = root / ".cache/objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    # `propose` hardlinks the run's outputs into the tier, then writes the proposal.
    os.link(out, blob)
    fs_clock_past(blob.stat().st_ctime_ns + 1_000_000_000, tmp_path / "probe")
    proposal = json.dumps({"files": [{"hash": digest}], "blobs": [{"hash": digest}]})
    # The proposal lands after the sweep scanned for proposals.
    shims = _shim(
        tmp_path / "shims",
        "sort",
        f"[ \"$1\" = -n ] && printf %s '{proposal}' > {control}/proposal.json\n"
        'exec /usr/bin/sort "$@"',
    )

    _run(root, mirrors=[str(mirror)], cap=1, idle=7, now=int(time.time()), shims=shims)

    assert (control / "proposal.json").exists()
    assert blob.exists(), "the undelivered proposal's blob was evicted"


def test_a_deleted_blob_takes_its_cache_key_before_the_next_deletion(
    root: Path, tmp_path: Path
) -> None:
    first = tier_blob(root / ".cache", b"a" * 5)
    second = tier_blob(root / ".cache", b"b" * 6)
    for i, blob in enumerate((first, second)):
        engine = root / f".cache/output-cache/k{i}.nc"
        engine.parent.mkdir(parents=True, exist_ok=True)
        os.link(blob, engine)
        pointer = root / f".cache/index/k{i}.nc"
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text(f"{blob.name} {blob.stat().st_size}\n")
    # The budget cuts the pass inside the second deletion.
    shims = _shim(
        tmp_path / "shims",
        "rm",
        f'case "$*" in *{second.name}*) sleep 5 ;; esac\nexec /bin/rm "$@"',
    )

    _run(root, budget=2, shims=shims)

    assert not first.exists()
    assert not (root / ".cache/output-cache/k0.nc").exists()
    assert not (root / ".cache/index/k0.nc").exists()


def test_budget_expiry_during_env_removal_releases_the_lock(
    root: Path, tmp_path: Path
) -> None:
    env = _env(root, LOCK_HASH)
    (env / "lib").mkdir()
    shims = _shim(
        tmp_path / "shims",
        "rm",
        'case "$*" in *-rf*envs/*) sleep 5 ;; esac\nexec /bin/rm "$@"',
    )

    _run(root, keep_envs=[], budget=2, shims=shims)

    assert not (root / "envs" / f"{LOCK_HASH}.lock").exists()


def test_an_env_refreshed_after_the_idle_check_is_kept_and_unlocked(
    root: Path, tmp_path: Path
) -> None:
    env = _env(root, LOCK_HASH)
    # A reuse touches `ready` between the idle check and the lock.
    shims = _shim(
        tmp_path / "shims",
        "mkdir",
        f'case "$*" in *.lock) touch {env}/ready ;; esac\nexec /bin/mkdir "$@"',
    )
    old = time.time() - 90 * 86400
    os.utime(env / "ready", (old, old))

    report = _run(root, keep_envs=[], now=int(time.time()), shims=shims)

    assert (env / "ready").exists()
    assert report.envs == 0
    assert not (root / "envs" / f"{LOCK_HASH}.lock").exists()


def test_a_failed_env_removal_leaves_only_trash_and_the_next_pass_clears_it(
    root: Path, tmp_path: Path
) -> None:
    env = _env(root, LOCK_HASH)
    trash = root / "envs" / f".gone-{LOCK_HASH}"
    shims = _shim(
        tmp_path / "shims",
        "rm",
        'case "$*" in *.gone-*) exit 1 ;; esac\nexec /bin/rm "$@"',
    )

    failed = _run(root, keep_envs=[], shims=shims)

    assert failed.envs == 0
    assert not env.exists()
    assert (trash / "ready").exists()
    assert not (root / "envs" / f"{LOCK_HASH}.lock").exists()

    retry = _run(root, keep_envs=[])

    assert not trash.exists()
    assert retry.envs == 1


def test_a_leftover_trash_of_an_env_in_the_keep_set_is_still_cleared(
    root: Path,
) -> None:
    trash = root / "envs" / f".gone-{KEEP_HASH}"
    (trash / "lib").mkdir(parents=True)

    _run(root, keep_envs=[KEEP_HASH])

    assert not trash.exists()


@pytest.mark.parametrize(
    "name",
    [
        "proj-1a2b3c4d",
        "my-results",
        PROJECT.upper(),
        "-" * 36,
        f"{PROJECT}.bak",
        "--------" + PROJECT[8:],
    ],
    ids=["basename-digest", "other", "upper", "dashes", "suffixed", "short"],
)
def test_a_directory_not_named_by_a_project_id_is_never_removed(
    root: Path, name: str
) -> None:
    (root / name / "data").mkdir(parents=True)

    report = _run(root)

    assert (root / name / "data").is_dir()
    assert report.mirrors == 0


def test_nothing_outside_the_remote_root_is_removed(root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "data").mkdir(parents=True)
    (outside / "data/a.nc").write_text("x")
    (root / PROJECT).symlink_to(outside)
    stale = root / OTHER_PROJECT
    stale.mkdir()
    (stale / "linked").symlink_to(outside)
    sibling = tmp_path / OTHER_PROJECT
    sibling.mkdir()

    report = _run(root)

    assert not stale.exists()
    assert report.mirrors == 1
    assert (root / PROJECT).is_symlink()
    assert (outside / "data/a.nc").read_text() == "x"
    assert sibling.is_dir()


@pytest.mark.parametrize("configured", ["", ".", "remote"], ids=["empty", "dot", "rel"])
def test_a_remote_root_that_is_not_absolute_is_not_swept(
    root: Path, tmp_path: Path, configured: str
) -> None:
    cwd_mirror = tmp_path / PROJECT
    inside = root / PROJECT
    for m in (cwd_mirror, inside):
        m.mkdir()
    plan = tmp_path / "plan"
    plan.write_text(plan_text([], []))
    command = sweep_command(
        configured,
        str(plan),
        budget=30,
        cap_bytes=None,
        idle_days=IDLE_DAYS,
        now=LATER,
    )

    out = subprocess.run(
        command, shell=True, cwd=tmp_path, capture_output=True, text=True, check=True
    )

    assert parse_report(out.stdout).skip_reason == "remote root is not absolute"
    assert cwd_mirror.is_dir()
    assert inside.is_dir()
