"""`ShellBackend` over a real `ProcessTransport`, real bash `run.sh`, fake `pixi`.

Every test runs the actual wrapper script (`build_wrapper_script`) as a real
subprocess against a temporary git checkout. Only `pixi` itself is faked
(`write_fake_pixi`), so `pixi run python -c "import ..."` and `pixi run
snakemake ...` behave exactly as the wrapper expects without needing a real
Snakemake install.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import threading
from pathlib import Path

import pytest

from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._models import JobCreate, JobStatusResponse
from runner._runstate import REASON_NEVER_STARTED
from runner._transports.process import ProcessTransport
from runner._wrapper import REASON_LOGGER_UNAVAILABLE
from runner.calls._envstore import EnvStore
from runner.calls._executor import LocalExecutor
from runner.calls._locks import WorkdirLocks
from runner.pixi import PixiLayout
from runner.plugin import LOGGER_PACKAGE, STORAGE_PACKAGE, plugin_files
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.procs import group_alive
from tests.support.runner import wait_for_exit, wait_for_state
from tests.support.waiting import async_wait_for, wait_for

JOB_ID = "job-1"
STATE_TIMEOUT = 15.0
EXIT_TIMEOUT = 30.0


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


def _control_dir(workdir: Path) -> Path:
    return workdir / control.APP_DIR / control.RUNS_DIR / JOB_ID


def _backend(pixi_path: Path, **overrides: object) -> ShellBackend:
    overrides.setdefault("local_runtime", "unsafe-process")
    config = RunnerConfig(pixi_path=str(pixi_path), launch_timeout=5.0, **overrides)
    return ShellBackend(ProcessTransport(10.0), config)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@pytest.fixture
def pixi_dir(tmp_path: Path) -> Path:
    d = tmp_path / "pixi_home"
    d.mkdir()
    return d


class TestCreate:
    async def test_writes_run_sh_and_plugin(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.2)
        backend = _backend(pixi)

        status, created = await backend.create(
            JOB_ID,
            JobCreate(workdir_path=str(workdir), git_sha="d" * 40),
        )

        assert created is True
        cdir = _control_dir(workdir)
        assert (cdir / control.RUN_SCRIPT).exists()
        assert os.access(cdir / control.RUN_SCRIPT, os.X_OK)
        for package, subdir in (
            (LOGGER_PACKAGE, control.PLUGIN_DIR),
            (STORAGE_PACKAGE, control.STORAGE_PLUGIN_DIR),
        ):
            for relpath, text in plugin_files(package).items():
                assert (cdir / subdir / relpath).read_text() == text

        assert status.git_sha == "d" * 40

    @pytest.mark.parametrize(
        ("defaults", "caller", "flag", "present", "absent"),
        [
            (
                [
                    "--cores",
                    "all",
                    "--keep-going",
                    "--set-resources",
                    "a:mem_mb=1",
                    "b:mem_mb=1",
                ],
                ["--set-resources", "b:mem_mb=9"],
                "--set-resources",
                ["--cores all --keep-going", "--set-resources a:mem_mb=1 b:mem_mb=9"],
                None,
            ),
            (
                ["--set-threads", "a=2", "b=3"],
                ["--set-thr", "a=4"],
                "--set-threads",
                ["--set-threads a=4 b=3"],
                "--set-thr ",
            ),
            (
                ["--config", "b=2"],
                ["-pC", "a=1"],
                "--config ",
                ["-p --config b=2 a=1"],
                "-pC",
            ),
        ],
        ids=["full-flag", "abbreviated", "clustered-short"],
    )
    async def test_run_sh_merges_sticky_args_per_key(
        self,
        workdir: Path,
        pixi_dir: Path,
        defaults: list[str],
        caller: list[str],
        flag: str,
        present: list[str],
        absent: str | None,
    ) -> None:
        backend = _backend(write_fake_pixi(pixi_dir), default_snakemake_args=defaults)

        await backend.create(
            JOB_ID, JobCreate(workdir_path=str(workdir), snakemake_args=caller)
        )

        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert script.count(flag) == 1
        assert all(fragment in script for fragment in present)
        assert absent is None or absent not in script

    async def test_never_writes_to_git_exclude(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        exclude = workdir / ".git" / "info" / "exclude"
        text = exclude.read_text() if exclude.exists() else ""
        assert control.APP_DIR not in text

    async def test_a_workdir_without_a_checkout_launches(
        self, tmp_path: Path, pixi_dir: Path
    ) -> None:
        plain = tmp_path / "not-a-repo"
        plain.mkdir()
        backend = _backend(write_fake_pixi(pixi_dir))

        status, created = await backend.create(
            JOB_ID, JobCreate(workdir_path=str(plain))
        )

        assert created is True
        assert status.git_sha is None
        assert (_control_dir(plain) / control.RUN_SCRIPT).exists()


class TestNeverStarted:
    async def test_wrapper_that_never_starts_is_queued_then_never_started(
        self,
        workdir: Path,
        pixi_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _no_spawn(*_args: object, **_kwargs: object) -> None:
            return None

        monkeypatch.setattr(ProcessTransport, "spawn_detached", _no_spawn)
        backend = _backend(write_fake_pixi(pixi_dir))
        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        assert status.state == "queued"
        assert (await backend.status(JOB_ID, str(workdir))).state == "queued"

        run_sh = _control_dir(workdir) / control.RUN_SCRIPT
        old = run_sh.stat().st_mtime - 60.0
        os.utime(run_sh, (old, old))
        final = await backend.status(JOB_ID, str(workdir))

        assert final.state == "exited"
        assert final.exit_code is None
        assert final.reason == REASON_NEVER_STARTED


class TestStatusAndTail:
    async def test_unlock_output_is_never_truncated_by_the_main_invocation(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        """The wrapper's `--unlock` line appends to the console log, and the
        main invocation right after it must append too. Truncating there
        would corrupt the app's byte-offset tailing (an offset already past
        the unlock output, then the file shrinking out from under it)."""
        pixi = write_fake_pixi(
            pixi_dir,
            unlock_lines=["unlocking"],
            lines=["line one", "line two"],
            sleep=0.2,
        )
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        console_path = _control_dir(workdir) / control.CONSOLE_LOG
        sizes: list[int] = []

        async def sampled_exit() -> JobStatusResponse | None:
            if console_path.exists():
                sizes.append(console_path.stat().st_size)
            status = await backend.status(JOB_ID, str(workdir))
            return status if status.state == "exited" else None

        final = await async_wait_for(
            sampled_exit,
            timeout=EXIT_TIMEOUT,
            interval=0.05,
            message="job never exited",
        )
        assert final.exit_code == 0

        console = console_path.read_text()
        assert "unlocking" in console
        assert "line one" in console
        assert "line two" in console
        assert console.index("unlocking") < console.index("line one")
        # Never shrinks. A truncating main invocation would drop the file
        # back below the unlock output's size partway through.
        assert sizes == sorted(sizes)

    async def test_nonzero_exit_code_surfaces(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, exit_code=3, sleep=0.1)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        assert final.exit_code == 3

    async def test_missing_plugin_fails_with_the_logger_reason(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(
            pixi_dir,
            has_plugin=False,
            python_stderr="pixi panicked: dist-info missing",
            sleep=0.1,
        )
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        assert final.exit_code == 1
        assert final.reason == REASON_LOGGER_UNAVAILABLE
        console = await backend.tail(JOB_ID, str(workdir), "console", 0, 65536)
        assert "pixi panicked: dist-info missing" in console.data
        events = await backend.tail(JOB_ID, str(workdir), "events", 0, 65536)
        assert events.data == ""

    async def test_status_surfaces_a_reason_file_beside_a_zero_exit(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
        assert (final.exit_code, final.reason) == (0, None)
        (_control_dir(workdir) / control.REASON_FILE).write_text("  because\n")

        again = await backend.status(JOB_ID, str(workdir))

        assert again.reason == "because"


class TestCancelAndDelete:
    async def test_cancel_on_a_sleeping_process_ends_exited_with_no_live_process(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        backend = _backend(pixi)
        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        assert status.state == "queued"
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=STATE_TIMEOUT
        )
        pid = int((_control_dir(workdir) / control.PID_FILE).read_text().strip())

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        assert result.exit_code is None
        with pytest.raises(ProcessLookupError):
            os.killpg(os.getpgid(pid), 0)

    async def test_cancel_right_after_create_leaves_no_live_process_group(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        pid_file = _control_dir(workdir) / control.PID_FILE
        # The wrapper may write its pid before or after the cancel, nothing may survive.

        def group_gone() -> bool | None:
            text = pid_file.read_text().strip() if pid_file.exists() else ""
            if not text:
                return None
            try:
                os.killpg(os.getpgid(int(text)), 0)
            except ProcessLookupError:
                return True
            return None

        await async_wait_for(
            group_gone,
            timeout=15.0,
            interval=0.05,
            message="no pid file, or its process group is still alive",
        )
        assert pid_file.exists()
        pid = int(pid_file.read_text().strip())
        with pytest.raises(ProcessLookupError):
            os.killpg(os.getpgid(pid), 0)

    async def test_a_run_that_deleted_run_sh_is_still_cancelled(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        backend = _backend(write_fake_pixi(pixi_dir, sleep=30.0))
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=STATE_TIMEOUT
        )
        pid = int((_control_dir(workdir) / control.PID_FILE).read_text().strip())
        (_control_dir(workdir) / control.RUN_SCRIPT).unlink()
        (_control_dir(workdir) / control.PID_FILE).unlink()

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        await async_wait_for(
            lambda: True if not group_alive(pid) else None,
            timeout=STATE_TIMEOUT,
            interval=0.05,
            message="the run's process group is still alive",
        )

    @pytest.mark.parametrize("max_duration", [None, 600], ids=["plain", "supervised"])
    async def test_a_cancel_kills_a_child_that_ignores_the_term(
        self, workdir: Path, max_duration: int | None
    ) -> None:
        backend = _backend(workdir)
        ready = workdir / "ready"
        script = Path(control.control_file(str(workdir), JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text(
            f"echo $$ > {script.parent / control.PID_FILE}\n"
            f"(trap '' TERM; ps -o pgid= -p $$ > {ready}; exec sleep 30) &\nsleep 30\n"
        )
        await backend._transport.spawn_detached(
            str(script), job_id=JOB_ID, workdir=str(workdir), max_duration=max_duration
        )
        pgid = await async_wait_for(
            lambda: (ready.exists() and ready.read_text().strip()) or None,
            timeout=STATE_TIMEOUT,
            message="the child never started",
        )
        try:
            await backend.cancel(JOB_ID, str(workdir))

            assert not group_alive(int(pgid))
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(int(pgid), signal.SIGKILL)

    @pytest.mark.parametrize("max_duration", [None, 600], ids=["plain", "supervised"])
    async def test_a_create_cancelled_during_its_spawn_leaves_no_process(
        self,
        workdir: Path,
        pixi_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        max_duration: int | None,
    ) -> None:
        popen = subprocess.Popen
        started: list[subprocess.Popen] = []
        spawned, finish = threading.Event(), threading.Event()

        def held_popen(argv: list[str], *args: object, **kwargs: object):
            runs_script = any(str(arg).endswith(control.RUN_SCRIPT) for arg in argv)
            if runs_script and max_duration is not None:
                # A supervisor yet to start its script, which `ps` cannot show.
                argv = [*argv[:2], "sleep 30", *argv[3:]]
            proc = popen(argv, *args, **kwargs)
            if runs_script:
                started.append(proc)
                if max_duration is None:
                    # Bash has opened the script once the script names its pid.
                    pid_file = _control_dir(workdir) / control.PID_FILE
                    wait_for(
                        lambda: True if pid_file.exists() else None,
                        timeout=STATE_TIMEOUT,
                        message="the run script never started",
                    )
                spawned.set()
                finish.wait(10)
            return proc

        monkeypatch.setattr(subprocess, "Popen", held_popen)
        backend = _backend(write_fake_pixi(pixi_dir, sleep=30.0))
        spec = JobCreate(workdir_path=str(workdir), max_duration_seconds=max_duration)
        create = asyncio.create_task(backend.create(JOB_ID, spec))
        try:
            assert await asyncio.to_thread(spawned.wait, 10)
            create.cancel()
            # The create must not end while its spawn is still going.
            done, _ = await asyncio.wait([create], timeout=0.2)
            assert not done
            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await create

            await async_wait_for(
                lambda: True if not group_alive(started[0].pid) else None,
                timeout=STATE_TIMEOUT,
                interval=0.05,
                message="the spawned process group is still alive",
            )
            assert not _control_dir(workdir).exists()
        finally:
            finish.set()
            for proc in started:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)

    async def test_a_directory_at_the_exit_path_does_not_block_a_cancel(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        backend = _backend(write_fake_pixi(pixi_dir, sleep=30.0))
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=STATE_TIMEOUT
        )
        pid = int((_control_dir(workdir) / control.PID_FILE).read_text().strip())
        (_control_dir(workdir) / control.EXIT_FILE).mkdir()
        (_control_dir(workdir) / control.CANCELLED_FILE).symlink_to(
            workdir / "victim.txt"
        )
        (workdir / "victim.txt").write_text("kept")

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        assert (workdir / "victim.txt").read_text() == "kept"
        assert not (_control_dir(workdir) / control.CANCELLED_FILE).is_symlink()
        await async_wait_for(
            lambda: True if not group_alive(pid) else None,
            timeout=STATE_TIMEOUT,
            interval=0.05,
            message="the run's process group is still alive",
        )


class TestStoreToken:
    async def test_token_file_is_private_and_only_written_when_given(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.2)
        backend = _backend(pixi, site_tier=str(workdir.parent / "cache"))

        await backend.create(
            JOB_ID,
            JobCreate(workdir_path=str(workdir), store_token="s3cret", store_host="h"),
        )

        token_file = _control_dir(workdir) / control.STORE_TOKEN_FILE
        assert token_file.read_text() == "s3cret"
        assert token_file.stat().st_mode & 0o777 == 0o600
        run_sh = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert "pypsa-app://h" in run_sh
        assert "s3cret" not in run_sh


class TestCreateWithCache:
    async def test_cache_flags_and_env_reach_the_fake_pixi(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, sleep=0.1, argv_log=argv_log)
        site_tier = tmp_path / "cache"
        backend = _backend(pixi, site_tier=str(site_tier))

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        lines = argv_log.read_text().splitlines()
        assert "--cache" in lines
        assert "--local-storage-prefix" in lines
        assert str(site_tier / "storage" / JOB_ID) in lines
        assert lines[-1] == "SNAKEMAKE_OUTPUT_CACHE=pypsa-app://"
        assert "--storage-pypsa-app-root" in lines
        assert str(site_tier) in lines
        assert (site_tier / "objects").is_dir()
        assert (site_tier / "index").is_dir()
        assert not (site_tier / "output-cache").exists()
        # The wrapper removes its own per-job storage subdirectory once
        # snakemake exits, so the shared parent survives empty rather than
        # leaking a cancelled run's leftovers into the next one.
        assert (site_tier / "storage").is_dir()
        assert list((site_tier / "storage").iterdir()) == []

    async def test_no_cache_flags_or_env_when_site_tier_unset(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, sleep=0.1, argv_log=argv_log)
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        lines = argv_log.read_text().splitlines()
        assert "--cache" not in lines
        assert lines[-1] == "SNAKEMAKE_OUTPUT_CACHE="

    async def test_cancel_removes_the_storage_prefix(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        site_tier = tmp_path / "cache"
        backend = _backend(pixi, site_tier=str(site_tier))
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        storage_dir = site_tier / "storage" / JOB_ID
        # The wrapper makes the storage dir only once the plugin probe passed.
        await async_wait_for(
            lambda: storage_dir.is_dir() or None,
            timeout=15.0,
            interval=0.05,
            message="storage dir never appeared",
        )
        assert storage_dir.is_dir()

        await backend.cancel(JOB_ID, str(workdir))

        assert not storage_dir.exists()


def _add_lock(workdir: Path, lock: str = "lock-a") -> None:
    (workdir / "pixi.lock").write_text(lock)
    (workdir / "pixi.toml").write_text("[project]\nname='x'\n")
    git("add", "-A", cwd=workdir)
    git("commit", "-m", "lock", cwd=workdir)


def _store_backend(pixi: Path, tmp_path: Path) -> tuple[ShellBackend, PixiLayout]:
    layout = PixiLayout.from_root(str(tmp_path / "store"))
    config = RunnerConfig(
        pixi_path=str(pixi), launch_timeout=5.0, local_runtime="unsafe-process"
    )
    store = EnvStore(layout, LocalExecutor("pixi", WorkdirLocks()), str(pixi))
    return ShellBackend(ProcessTransport(10.0), config, store), layout


class TestCreateWithEnvStore:
    async def test_run_uses_the_store_env_and_installs_once(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, argv_log=argv_log)
        backend, layout = _store_backend(pixi, tmp_path)
        _add_lock(workdir)
        second = tmp_path / "second"
        _init_git_repo(second)
        _add_lock(second)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(second)))
        await wait_for_exit(backend, JOB_ID, str(second), timeout=EXIT_TIMEOUT)

        (env_dir,) = [p for p in Path(layout.envs_dir).iterdir() if p.is_dir()]
        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert str(env_dir / "pixi.toml") in script
        assert "--no-install" in script
        assert " install" not in script
        assert not (workdir / ".pixi").exists()
        assert not (second / ".pixi").exists()
        log = argv_log.read_text().splitlines()
        assert log.count("install --locked") == 1
        assert f"INSTALL_PWD={env_dir}" in log
        assert f"MANIFEST={env_dir / 'pixi.toml'}" in log
        runs = [line for line in log if line.startswith("SNAKEMAKE_OUTPUT_CACHE=")]
        manifests = [line for line in log if line.startswith("MANIFEST=")]
        assert len(manifests) == len(runs) > 0
        assert set(manifests) == {f"MANIFEST={env_dir / 'pixi.toml'}"}

    async def test_an_edited_manifest_installs_a_second_env(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, argv_log=argv_log)
        backend, layout = _store_backend(pixi, tmp_path)
        _add_lock(workdir)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        (workdir / "pixi.toml").write_text("[project]\nname='y'\n")
        await backend.create("job-2", JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, "job-2", str(workdir), timeout=EXIT_TIMEOUT)

        envs = [p for p in Path(layout.envs_dir).iterdir() if p.is_dir()]
        assert len(envs) == 2
        assert argv_log.read_text().splitlines().count("install --locked") == 2

    async def test_without_a_store_there_is_no_env_and_run_sh_is_unchanged(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        assert await backend.ensure_env(str(workdir)) is None
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert "--manifest-path" not in script


class TestLocalSeam:
    async def test_build_backend_uses_the_seams_env(self, tmp_path: Path) -> None:
        from runner._backend import build_backend
        from runner._local import LocalExec
        from runner.calls._budget import TurnBudget

        seam = LocalExec(env={"ONLY_VAR": "seam"}, budget=TurnBudget(1, 1, 1, 1))
        config = RunnerConfig(local_runtime="unsafe-process", launch_timeout=5.0)
        backend = build_backend(config, local=seam)

        result = await backend._transport.run('echo "${ONLY_VAR}:${HOME-unset}"')

        assert result.stdout.strip() == "seam:unset"
        assert backend._envs is seam.surface().envs
