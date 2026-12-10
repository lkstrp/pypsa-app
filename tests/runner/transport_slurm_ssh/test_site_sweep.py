"""The z3 site sweep script, run with `sh` over a temporary remote root."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner.transports.site_sweep import parse_report, plan_text, sweep_command

if TYPE_CHECKING:
    from runner.transports.site_sweep import SweepReport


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


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(
    root: Path,
    *,
    mirrors: list[str] | None = None,
    keep_envs: list[str] | None = None,
    cap: int | None = None,
    idle: int = IDLE_DAYS,
    now: int = LATER,
) -> SweepReport:
    plan = root / ".sweep-plan"
    plan.write_text(plan_text(mirrors or [], keep_envs))
    command = sweep_command(
        str(root), str(plan), budget=30, cap_bytes=cap, idle_days=idle, now=now
    )
    out = subprocess.run(
        command, shell=True, capture_output=True, text=True, check=True
    )
    return parse_report(out.stdout)


def _blob(root: Path, data: bytes) -> Path:
    digest = _sha(data)
    path = root / ".cache/objects" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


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
    stale = root / "proj-aaaaaaaa"
    live = root / "proj-bbbbbbbb"
    for m in (stale, live):
        (m / "results").mkdir(parents=True)
        (m / "results/a.nc").write_text("x")

    report = _run(root, mirrors=[str(live)])

    assert not stale.exists()
    assert live.is_dir()
    assert report.mirrors == 1


def test_a_mirror_with_a_live_run_or_undelivered_proposal_is_kept(root: Path) -> None:
    running = root / "run-aaaaaaaa"
    proposed = root / "prop-bbbbbbbb"
    (running / ".pypsa-app/runs/r1").mkdir(parents=True)
    (proposed / ".pypsa-app/runs/r1").mkdir(parents=True)
    (proposed / ".pypsa-app/runs/r1/exitcode").write_text("0")
    (proposed / ".pypsa-app/runs/r1/proposal.json").write_text("{}")

    _run(root)

    assert running.is_dir()
    assert proposed.is_dir()


def test_a_recent_mirror_is_kept(root: Path) -> None:
    mirror = root / "proj-aaaaaaaa"
    mirror.mkdir()

    _run(root, now=int(time.time()))

    assert mirror.is_dir()


def test_idle_blobs_go_and_a_proposal_named_blob_survives(root: Path) -> None:
    idle = _blob(root, b"idle")
    named = _blob(root, b"proposed")
    control = root / "stale-cccccccc/.pypsa-app/runs/r1"
    control.mkdir(parents=True)
    (control / "proposal.json").write_text(
        json.dumps({"files": [{"path": "a", "hash": _sha(b"proposed")}]})
    )

    report = _run(root)

    assert not idle.exists()
    assert named.exists()
    assert report.objects == 1


def test_a_delivered_proposal_no_longer_protects(root: Path) -> None:
    named = _blob(root, b"proposed")
    control = root / "stale-cccccccc/.pypsa-app/runs/r1"
    control.mkdir(parents=True)
    (control / "proposal.json").write_text(
        json.dumps({"bundle_hash": _sha(b"proposed")})
    )
    (control / "delivered.json").write_text("{}")

    _run(root)

    assert not named.exists()


def test_a_blob_linked_from_a_live_mirror_survives(root: Path) -> None:
    mirror = root / "proj-bbbbbbbb"
    mirror.mkdir()
    linked = _blob(root, b"linked")
    (mirror / "a.nc").symlink_to(linked)
    other = _blob(root, b"other")

    _run(root, mirrors=[str(mirror)])

    assert linked.exists()
    assert not other.exists()


def test_a_blob_named_by_a_live_mirrors_staged_rows_survives(root: Path) -> None:
    mirror = root / "proj-bbbbbbbb"
    ctl = mirror / ".pypsa-app/runs/job-1"
    ctl.mkdir(parents=True)
    staged = _blob(root, b"staged")
    (ctl / "snapshot.json").write_text(
        json.dumps({"files": [{"path": "a.nc", "hash": _sha(b"staged"), "size": 6}]})
    )
    other = _blob(root, b"other")

    _run(root, mirrors=[str(mirror)])

    assert staged.exists()
    assert not other.exists()


def test_a_blob_behind_an_engine_pointer_of_a_live_mirror_survives(root: Path) -> None:
    mirror = root / "proj-bbbbbbbb"
    mirror.mkdir()
    blob = _blob(root, b"cached")
    engine = root / ".cache/output-cache/key.nc"
    engine.parent.mkdir(parents=True)
    os.link(blob, engine)
    pointer = root / ".cache/index/key.nc"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(f"{_sha(b'cached')} 6\n")
    (mirror / "a.nc").symlink_to(engine)

    _run(root, mirrors=[str(mirror)])

    assert blob.exists()
    assert engine.exists()


def test_a_deleted_blob_takes_its_pointer_and_engine_file(root: Path) -> None:
    blob = _blob(root, b"cached")
    engine = root / ".cache/output-cache/key.nc"
    engine.parent.mkdir(parents=True)
    os.link(blob, engine)
    pointer = root / ".cache/index/key.nc"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(f"{_sha(b'cached')} 6\n")

    _run(root)

    assert not blob.exists()
    assert not engine.exists()
    assert not pointer.exists()


def test_a_use_record_keeps_a_blob_past_its_ctime(root: Path) -> None:
    blob = _blob(root, b"used")
    record = root / ".cache/uses" / blob.parent.name / blob.name
    record.parent.mkdir(parents=True)
    record.touch()
    os.utime(record, (LATER, LATER))

    _run(root, now=LATER + 86400)

    assert blob.exists()


def test_the_cap_evicts_the_least_recently_used_first(root: Path) -> None:
    old = _blob(root, b"o" * 100)
    new = _blob(root, b"n" * 100)
    for blob, when in ((old, LATER - 2000), (new, LATER - 1000)):
        record = root / ".cache/uses" / blob.parent.name / blob.name
        record.parent.mkdir(parents=True, exist_ok=True)
        record.touch()
        os.utime(record, (when, when))
    # Both ctimes are now(), so the records decide only once now sits past them.
    now = int(time.time())
    for blob, when in ((old, now + 10), (new, now + 20)):
        record = root / ".cache/uses" / blob.parent.name / blob.name
        os.utime(record, (when, when))

    report = _run(root, cap=150, idle=IDLE_DAYS, now=now + 30)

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


def test_an_env_with_an_unknown_keep_set_or_held_lock_is_kept(root: Path) -> None:
    unknown = _env(root, LOCK_HASH)
    locked = _env(root, "d" * 64)
    (root / "envs" / f"{'d' * 64}.lock").mkdir()

    _run(root, keep_envs=None)
    assert unknown.is_dir()

    _run(root, keep_envs=[])
    assert not unknown.exists()
    assert locked.is_dir()


def test_a_missing_plan_file_skips(root: Path) -> None:
    command = sweep_command(
        str(root), str(root / "nope"), budget=30, cap_bytes=None, idle_days=1, now=LATER
    )

    out = subprocess.run(
        command, shell=True, capture_output=True, text=True, check=True
    )

    assert parse_report(out.stdout).skip_reason == "no plan file"


async def test_the_transport_sweep_writes_the_plan_and_reports(
    make_transport, workdir: Path, remote_root: Path
) -> None:
    transport = make_transport()
    live = Path(await transport.mirror(str(workdir)))
    stale = remote_root / "old-aaaaaaaa"
    for m in (live, stale):
        m.mkdir(parents=True)

    report = await transport.sweep([str(live)], [], 30, idle_days=1)

    assert live.is_dir()
    assert report.skip_reason is None
    assert (remote_root / ".cache/sweep-plan").read_text().startswith(f"M {live}\n")


def test_a_deleted_blob_drops_its_whole_directory_cache_entry(root: Path) -> None:
    gone = _blob(root, b"first")
    sibling = _blob(root, b"second")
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
    skipped = _blob(root, b"s" * 100)
    (skipped.parent / f"{skipped.name}.partial").touch()
    lru = _blob(root, b"l" * 100)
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
