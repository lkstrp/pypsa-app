"""`SlurmSshTransport` terminate, probe, stage and the profile, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._errors import JobNotFoundError, TransportError
from runner._models import JobCreate, JobStatusResponse
from runner._transports.slurm_ssh import (
    REASON_PROFILE_INVALID,
    REASON_PROFILE_MISSING,
    ProfileError,
    ProfileResources,
    SlurmSshTransport,
    parse_profile_resources,
)
from runner._transports.ssh import SshTarget
from tests.runner.helpers import write_executable
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl
from tests.support.procs import group_alive
from tests.support.slurm_shim import write_slurm_profile
from tests.support.waiting import async_wait_for, let_run

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


# --- terminate --------------------------------------------------------------


RUN_UUID = "0f8e2a4c-1b3d-4e5f-8a9b-0c1d2e3f4a5b"
OTHER_UUID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"


async def _record_runs(
    transport: SlurmSshTransport, workdir: Path, job_id: str, *names: str
) -> None:
    await transport.write_file(
        str(control.control_file(str(workdir), job_id, control.SLURM_RUNS_FILE)),
        "".join(f"{name}\n" for name in names),
    )


async def _write_run_script(
    transport: SlurmSshTransport, workdir: Path, job_id: str
) -> None:
    """A launched run's marker, without which `cancel` reads no run."""
    await transport.write_file(
        str(control.control_file(str(workdir), job_id, control.RUN_SCRIPT)), ""
    )


async def test_terminate_scancels_the_runs_own_allocations_and_signals_the_group(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    mirror = await transport.mirror()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID, RUN_UUID)
    # A later run in the same mirror records its own allocations.
    await _record_runs(transport, workdir, "later-run", OTHER_UUID)
    (shim_dir / "squeue.txt").write_text(
        f"12345 RUNNING {RUN_UUID}\n67890 RUNNING {OTHER_UUID}\n"
    )

    assert await transport.terminate(JOB_ID, str(workdir)) is True

    scancels = [
        line
        for line in (shim_dir / "calls.log").read_text().splitlines()
        if line.startswith("scancel ")
    ]
    assert scancels == ["scancel 12345"]
    assert "squeue --user=u " in (shim_dir / "calls.log").read_text()
    assert live_group.wait(timeout=5) != 0
    # A termination writes no marker, ShellBackend owns that.
    assert not (_rctl(mirror) / "cancelled").exists()


async def test_terminate_without_recorded_allocations_scancels_nothing(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )

    assert await transport.terminate(JOB_ID, str(workdir)) is True

    calls = (shim_dir / "calls.log").read_text().splitlines()
    assert not [line for line in calls if line.startswith("scancel ")]
    assert live_group.wait(timeout=5) != 0


@pytest.fixture
def term_proof_group() -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        ["bash", "-c", "trap '' TERM; sleep 30 & echo trapped; wait"],
        start_new_session=True,
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline() == b"trapped\n"
    yield proc
    proc.kill()
    proc.wait()
    proc.stdout.close()


async def test_terminate_force_kills_a_term_ignoring_group(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    term_proof_group: subprocess.Popen[bytes],
) -> None:
    proc = term_proof_group
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(proc.pid)
    )

    assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

    assert proc.wait(timeout=5) == -9


async def test_soft_terminate_leaves_a_lingering_group_to_the_caller(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    term_proof_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")),
        str(term_proof_group.pid),
    )

    assert await transport.terminate(JOB_ID, str(workdir)) is True

    # One read: the backend's cancel budget covers waiting for the group.
    calls = (shim_dir / "calls.log").read_text().splitlines()
    assert len([c for c in calls if c.startswith("squeue")]) == 1
    assert term_proof_group.poll() is None


@pytest.mark.parametrize(
    ("force", "group", "exit_code"),
    [(False, "live_group", None), (True, "term_proof_group", -9)],
    ids=["soft", "force"],
)
async def test_terminate_under_a_remote_root_with_a_space_scancels_and_kills_the_group(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    tmp_path: Path,
    request: pytest.FixtureRequest,
    *,
    force: bool,
    group: str,
    exit_code: int | None,
) -> None:
    proc: subprocess.Popen[bytes] = request.getfixturevalue(group)
    root = tmp_path / "my scratch"
    root.mkdir()
    transport = make_transport(remote_root=str(root))
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(proc.pid)
    )
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"12345 RUNNING {RUN_UUID}\n")

    assert await transport.terminate(JOB_ID, str(workdir), force=force) is True

    scancels = [
        line
        for line in (shim_dir / "calls.log").read_text().splitlines()
        if line.startswith("scancel ")
    ]
    assert scancels == ["scancel 12345"]
    code = proc.wait(timeout=5)
    assert code == exit_code if exit_code is not None else code != 0


async def test_terminate_without_a_user_asks_for_the_login_nodes_user(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, shim_dir: Path
) -> None:
    transport = make_transport(target=SshTarget(name="c", host="c"))
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)

    assert await transport.terminate(JOB_ID, str(workdir)) is False

    user = os.environ.get("USER") or getpass.getuser()
    assert f"squeue --user={user} " in (shim_dir / "calls.log").read_text()


async def test_terminate_cancels_an_allocation_submitted_after_the_first_read(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
) -> None:
    transport = make_transport()
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"12345 RUNNING {RUN_UUID}\n")
    (shim_dir / "squeue.late").write_text(f"12346 PENDING {RUN_UUID}\n")

    assert await transport.terminate(JOB_ID, str(workdir)) is True

    calls = (shim_dir / "calls.log").read_text()
    assert "scancel 12345" in calls
    assert "scancel 12346" in calls
    assert (shim_dir / "squeue.txt").read_text() == ""


async def test_terminate_counts_a_completing_allocation_as_cancelled(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
) -> None:
    transport = make_transport()
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"12345 COMPLETING {RUN_UUID}\n")

    assert await transport.terminate(JOB_ID, str(workdir)) is False

    calls = (shim_dir / "calls.log").read_text().splitlines()
    assert not [c for c in calls if c.startswith("scancel")]


async def test_terminate_raises_when_an_allocation_survives_the_readback(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
) -> None:
    # The readback sleeps 1 s between rounds; a no-op for that keeps all rounds
    # instant and leaves `timeout`'s own watchdog sleep real.
    write_executable(
        shim_dir, "sleep", '#!/bin/sh\n[ "$1" = 1 ] || exec /bin/sleep "$@"\n'
    )
    transport = make_transport()
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"12345 RUNNING {RUN_UUID}\n")
    (shim_dir / "scancel.sticky").touch()

    with pytest.raises(TransportError, match="12345"):
        await transport.terminate(JOB_ID, str(workdir))


async def test_terminate_raises_when_squeue_fails(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
) -> None:
    (shim_dir / "squeue.fail").touch()

    with pytest.raises(TransportError, match="squeue failed"):
        await make_transport().terminate(JOB_ID, str(workdir))


async def test_terminate_without_a_pid_file_signals_nothing(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    assert await make_transport().terminate(JOB_ID, str(workdir)) is False


# --- found by run id --------------------------------------------------------


async def _spawn_run(
    transport: SlurmSshTransport, workdir: Path, *, before: str = ""
) -> tuple[Path, int]:
    """Launch a run on the mirror and return its remote control dir and group."""
    script = str(control.control_file(str(workdir), JOB_ID, control.RUN_SCRIPT))
    rctl = _rctl(await transport.mirror())
    await transport.write_file(
        script,
        f'#!/bin/bash\n{before}echo $$ > "{rctl}/pid"\nsleep 30\n',
        executable=True,
    )
    await transport.spawn_detached(script, job_id=JOB_ID, workdir=str(workdir))
    pid = await async_wait_for(
        lambda: (
            ((rctl / "pid").exists() and (rctl / "pid").read_text().strip()) or None
        ),
        timeout=15.0,
        message="pid file never appeared",
    )
    return rctl, int(pid)


async def test_a_run_without_run_sh_and_pid_is_held_and_terminated(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    rctl, pgid = await _spawn_run(transport, workdir)
    try:
        (rctl / "run.sh").unlink()
        (rctl / "pid").unlink()

        assert await transport.holds(JOB_ID, str(workdir)) is True
        assert await transport.is_alive(JOB_ID, str(workdir)) is True
        assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

        assert await transport.holds(JOB_ID, str(workdir)) is False
        assert await transport.is_alive(JOB_ID, str(workdir)) is False
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)


async def test_a_child_that_outlives_the_term_is_killed_without_control_files(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    child = '( trap "" TERM; exec sleep 30 ) &\n'
    rctl, pgid = await _spawn_run(transport, workdir, before=child)
    try:
        shutil.rmtree(rctl)

        status = await _shell(transport).cancel(JOB_ID, str(workdir))

        assert status.state == "exited"
        assert not group_alive(pgid)
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)


async def test_allocations_of_a_run_that_removed_its_record_are_cancelled(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, shim_dir: Path
) -> None:
    transport = make_transport()
    rctl = _rctl(await transport.mirror())
    await _write_run_script(transport, workdir, JOB_ID)
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (rctl / control.HEARTBEAT_FILE).touch()
    queue = shim_dir / "squeue.txt"
    queue.write_text(f"12345 RUNNING {RUN_UUID}\n67890 RUNNING {OTHER_UUID}\n")
    status = await _shell(transport).status(JOB_ID, str(workdir))
    assert status.state == "running"
    shutil.rmtree(rctl)

    # Another worker's transport, which remembers nothing itself.
    shell = _shell(make_transport())
    await shell.delete(JOB_ID, str(workdir))

    assert queue.read_text() == f"67890 RUNNING {OTHER_UUID}\n"
    assert not Path(control.control_dir(str(workdir), JOB_ID)).exists()
    with pytest.raises(JobNotFoundError):
        await shell.cancel(JOB_ID, str(workdir))


async def test_a_run_that_floods_its_record_is_still_killed(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    pid_file = control.control_file(str(workdir), JOB_ID, control.PID_FILE)
    await transport.write_file(str(pid_file), str(live_group.pid))
    for batch in range(2):
        names = [f"{batch:08x}-0000-4000-8000-{i:012x}" for i in range(1700)]
        await _record_runs(transport, workdir, JOB_ID, *names)
        await transport.observe(JOB_ID, str(workdir))

    assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

    assert live_group.wait(timeout=5) == -signal.SIGKILL


async def test_a_kept_name_that_is_no_run_id_never_reaches_the_shell(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, tmp_path: Path
) -> None:
    kept = control.control_file(str(workdir), JOB_ID, control.SLURM_RUNS_FILE)
    Path(kept).parent.mkdir(parents=True)
    injected = tmp_path / "injected"
    Path(kept).write_text(f"';touch${{IFS}}{injected};'\n")

    await make_transport().confirm_stopped(JOB_ID, str(workdir))

    assert not injected.exists()


async def test_a_name_recorded_after_another_is_kept_too(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, shim_dir: Path
) -> None:
    transport = make_transport()
    await _record_runs(transport, workdir, JOB_ID, OTHER_UUID)
    await transport.observe(JOB_ID, str(workdir))
    await _record_runs(transport, workdir, JOB_ID, OTHER_UUID, RUN_UUID)
    await transport.observe(JOB_ID, str(workdir))
    shutil.rmtree(_rctl(await transport.mirror()))
    (shim_dir / "squeue.txt").write_text(f"12345 RUNNING {RUN_UUID}\n")

    assert await transport.holds(JOB_ID, str(workdir)) is True


@pytest.mark.parametrize("queue_fails", [False, True], ids=["cancelled", "unread"])
async def test_a_dead_controllers_allocations_are_cancelled_before_it_reads_exited(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    *,
    queue_fails: bool,
) -> None:
    transport = make_transport(launch_timeout=0)
    await _write_run_script(transport, workdir, JOB_ID)
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    queue = shim_dir / "squeue.txt"
    queue.write_text(f"12345 PENDING {RUN_UUID}\n67890 RUNNING {OTHER_UUID}\n")
    if queue_fails:
        (shim_dir / "squeue.fail").touch()

    status = await _shell(transport).status(JOB_ID, str(workdir))

    assert status.state == ("running" if queue_fails else "exited")
    assert status.exit_code is None
    if not queue_fails:
        assert queue.read_text() == f"67890 RUNNING {OTHER_UUID}\n"


async def test_a_run_with_allocations_is_held_while_the_queue_is_unreadable(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, shim_dir: Path
) -> None:
    transport = make_transport()
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    assert await transport.holds(JOB_ID, str(workdir)) is False

    (shim_dir / "squeue.fail").touch()

    assert await transport.holds(JOB_ID, str(workdir)) is True


async def test_terminate_signals_the_found_group_over_a_forged_pid_file(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    rctl, pgid = await _spawn_run(transport, workdir)
    try:
        (rctl / "pid").write_text(str(live_group.pid))

        assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

        assert await transport.holds(JOB_ID, str(workdir)) is False
        assert live_group.poll() is None
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)


async def test_the_lookup_does_not_match_its_own_shell(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    assert await make_transport().holds(JOB_ID, str(workdir)) is False


async def test_a_pid_file_holding_more_than_a_pid_reaches_no_process(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")),
        f"{live_group.pid} {live_group.pid}",
    )

    assert await transport.is_alive(JOB_ID, str(workdir)) is False
    assert await transport.terminate(JOB_ID, str(workdir), force=True) is False
    assert live_group.poll() is None


@pytest.mark.parametrize("method", ["holds", "is_alive", "terminate"])
async def test_a_failed_process_listing_raises(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    method: str,
) -> None:
    write_executable(shim_dir, "ps", "#!/bin/sh\nexit 1\n")

    with pytest.raises(TransportError, match="cannot list processes"):
        await getattr(make_transport(), method)(JOB_ID, str(workdir))


# --- probe ------------------------------------------------------------------


async def test_probe_is_none_over_the_shim(
    make_transport: Callable[..., SlurmSshTransport],
) -> None:
    assert await make_transport().probe() is None


@pytest.mark.parametrize(
    ("shim", "script", "expected"),
    [
        ("sinfo", "echo 'slurmctld unreachable' >&2\nexit 1", "slurmctld unreachable"),
        ("ssh", "echo 'connection refused' >&2\nexit 255", "connection refused"),
    ],
    ids=["sinfo-stderr", "ssh-error"],
)
async def test_probe_carries_the_failing_commands_stderr(
    make_transport: Callable[..., SlurmSshTransport],
    shim_dir: Path,
    shim: str,
    script: str,
    expected: str,
) -> None:
    (shim_dir / shim).write_text(f"#!/bin/bash\n{script}\n")

    assert await make_transport().probe() == expected


async def test_probe_carries_the_timeout_text(
    make_transport: Callable[..., SlurmSshTransport],
    shim_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (shim_dir / "ssh").write_text("#!/bin/bash\nexec sleep 5\n")
    monkeypatch.setattr("runner._transports.slurm_ssh.PROBE_TIMEOUT", 0.2)

    detail = await make_transport().probe()

    assert detail is not None
    assert "timed out" in detail


# --- stage ------------------------------------------------------------------


async def test_stage_without_a_site_store_only_creates_the_mirror_and_control_dir(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = await transport.mirror()

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert _rctl(mirror).is_dir()
    assert sorted(p.name for p in Path(mirror).iterdir()) == [".pypsa-app"]


# --- profile ----------------------------------------------------------------


async def test_resolve_profile_prefers_the_user_profile_and_v8_file(
    make_transport: Callable[..., SlurmSshTransport], tmp_path: Path
) -> None:
    xdg = tmp_path / "xdg"
    write_slurm_profile(xdg, partition="plain")
    write_slurm_profile(xdg, partition="v8", account="acct", filename="config.v8+.yaml")

    resolved = await make_transport().resolve_profile()

    assert resolved == ProfileResources(partition="v8", account="acct")


async def test_resolve_profile_falls_back_to_the_system_root(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = tmp_path / "system"
    write_slurm_profile(system, partition="sys")
    monkeypatch.setattr(
        "runner._transports.slurm_ssh.SYSTEM_PROFILE_ROOT", str(system / "snakemake")
    )

    resolved = await make_transport().resolve_profile()

    assert resolved.partition == "sys"


async def test_resolve_profile_missing_raises_the_prose(
    make_transport: Callable[..., SlurmSshTransport],
) -> None:
    with pytest.raises(ProfileError) as info:
        await make_transport().resolve_profile()

    assert str(info.value) == REASON_PROFILE_MISSING.format(
        name="slurm", host="cluster"
    )


async def test_resolve_profile_malformed_raises_the_prose(
    make_transport: Callable[..., SlurmSshTransport], tmp_path: Path
) -> None:
    path = write_slurm_profile(tmp_path / "xdg")
    path.write_text("- just\n- a list\n")

    with pytest.raises(ProfileError) as info:
        await make_transport().resolve_profile()

    assert str(info.value) == REASON_PROFILE_INVALID.format(
        name="slurm", host="cluster"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "default-resources:\n  slurm_partition: p\n  slurm_account: a\n",
            ProfileResources("p", "a"),
        ),
        (
            "default-resources:\n  - slurm_partition='q q'\n  - slurm_account=${A}\n",
            ProfileResources("q q", None),
        ),
        (
            'default-resources:\n  - slurm_partition="hi"\n',
            ProfileResources("hi", None),
        ),
        ("jobs: 3\n", ProfileResources(None, None)),
    ],
    ids=["mapping", "quoted-and-unsafe", "double-quoted", "no-resources"],
)
def test_parse_profile_resources(text: str, expected: ProfileResources) -> None:
    assert parse_profile_resources(text) == expected


def test_parse_profile_resources_rejects_a_non_mapping() -> None:
    with pytest.raises(ProfileError):
        parse_profile_resources("- a\n")


async def test_soft_terminate_stays_within_the_cancel_budget(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    term_proof_group: subprocess.Popen[bytes],
) -> None:
    write_executable(
        shim_dir,
        "sleep",
        '#!/bin/sh\n[ "$1" = 1 ] || exec /bin/sleep "$@"\n'
        f'echo "sleep $*" >> {shim_dir / "calls.log"}\n',
    )
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")),
        str(term_proof_group.pid),
    )
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"12345 RUNNING {RUN_UUID}\n")
    (shim_dir / "scancel.sticky").touch()

    await transport.terminate(JOB_ID, str(workdir))

    calls = (shim_dir / "calls.log").read_text().splitlines()
    # ShellBackend's soft budget is 5 s; the soft call alone must not exceed it.
    assert len([c for c in calls if c.startswith("sleep")]) < 5


def _shell(transport: SlurmSshTransport) -> ShellBackend:
    return ShellBackend(transport, RunnerConfig(local_runtime="slurm"))


def _running_shell(transport: SlurmSshTransport) -> ShellBackend:
    shell = _shell(transport)

    async def _running(*_: object) -> JobStatusResponse:
        return JobStatusResponse(job_id=JOB_ID, state="running")

    shell._status = _running  # the run's control files are out of scope here
    return shell


async def test_cancel_escalates_to_kill_when_squeue_fails(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    term_proof_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")),
        str(term_proof_group.pid),
    )
    await _write_run_script(transport, workdir, JOB_ID)
    (shim_dir / "squeue.fail").touch()
    shell = _running_shell(transport)

    with contextlib.suppress(TransportError):
        await shell.cancel(JOB_ID, str(workdir))

    # A TERM-ignoring group must still be force-killed.
    assert term_proof_group.wait(timeout=5) == -9


async def test_forced_terminate_reports_a_group_that_outlives_kill(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    for name, body in (("sleep", "exit 0"), ("ps", f'echo "{live_group.pid} D"')):
        write_executable(shim_dir, name, f"#!/bin/sh\n{body}\n")
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )

    # A member stuck in D state survives the KILL: the stop is unconfirmed.
    with pytest.raises(TransportError):
        await transport.terminate(JOB_ID, str(workdir), force=True)


async def test_cancel_reads_the_queue_after_the_group_is_gone(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )
    await _write_run_script(transport, workdir, JOB_ID)
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    # Empty first read; a submission in flight lands right after it.
    (shim_dir / "squeue.late").write_text(f"12346 PENDING {RUN_UUID}\n")

    await _running_shell(transport).cancel(JOB_ID, str(workdir))

    assert (shim_dir / "squeue.txt").read_text() == ""


async def test_retry_after_failed_squeue_reconciles_the_scheduler(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )
    await _write_run_script(transport, workdir, JOB_ID)
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"12345 RUNNING {RUN_UUID}\n")
    (shim_dir / "squeue.fail").touch()
    shell = _running_shell(transport)

    with pytest.raises(TransportError):
        await shell.cancel(JOB_ID, str(workdir))
    assert live_group.wait(timeout=5) is not None

    # squeue is back; the retry sees the group gone, so the run reads exited.
    (shim_dir / "squeue.fail").unlink()

    async def _exited(*_: object) -> JobStatusResponse:
        return JobStatusResponse(job_id=JOB_ID, state="exited")

    shell._status = _exited
    await shell.cancel(JOB_ID, str(workdir))

    assert (shim_dir / "squeue.txt").read_text() == ""


async def test_failed_squeue_falls_back_to_a_name_scoped_scancel(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
) -> None:
    transport = make_transport()
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.fail").touch()

    with pytest.raises(TransportError):
        await transport.confirm_stopped(JOB_ID, str(workdir))

    calls = (shim_dir / "calls.log").read_text().splitlines()
    assert f"scancel --user=u --name={RUN_UUID}" in calls


async def test_delete_keeps_the_recorded_names_while_the_stop_is_unconfirmed(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
) -> None:
    transport = make_transport()
    mirror = await transport.mirror()
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.fail").touch()
    shell = _running_shell(transport)

    async def _exited(*_: object) -> JobStatusResponse:
        return JobStatusResponse(job_id=JOB_ID, state="exited")

    shell._status = _exited
    with pytest.raises(TransportError):
        await shell.delete(JOB_ID, str(workdir))

    assert (_rctl(mirror) / control.SLURM_RUNS_FILE).exists()


async def test_queue_matcher_skips_a_multiword_name_sharing_the_first_word(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)
    (shim_dir / "squeue.txt").write_text(f"999 RUNNING {RUN_UUID} other job\n")

    assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

    assert "999" in (shim_dir / "squeue.txt").read_text()


async def test_soft_terminate_bounds_a_slow_squeue(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    term_proof_group: subprocess.Popen[bytes],
) -> None:
    (shim_dir / "squeue").write_text("#!/bin/sh\nexec sleep 30\n")
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")),
        str(term_proof_group.pid),
    )
    await _record_runs(transport, workdir, JOB_ID, RUN_UUID)

    started = time.monotonic()
    await transport.terminate(JOB_ID, str(workdir))

    # ShellBackend's soft budget is 5 s; a hung read must leave room for the KILL.
    assert time.monotonic() - started < 5
    assert term_proof_group.poll() is None


async def test_a_cancelled_spawn_ends_its_ssh_call_first(
    make_transport, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = make_transport()
    entered, finish = asyncio.Event(), asyncio.Event()
    ran: list[str] = []

    async def run(command: str, **kwargs: object) -> None:
        entered.set()
        await finish.wait()
        ran.append(command)

    script = str(control.control_file(str(workdir), JOB_ID, control.RUN_SCRIPT))
    await transport.mirror()
    await transport.target_path(script)
    monkeypatch.setattr(transport.session, "run", run)
    spawn = asyncio.create_task(
        transport.spawn_detached(script, job_id=JOB_ID, workdir=str(workdir))
    )
    await entered.wait()

    spawn.cancel()
    await let_run()
    assert not spawn.done()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await spawn

    assert "setsid" in ran[0]
