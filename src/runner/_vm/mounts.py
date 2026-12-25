"""The guest env dicts, mount constructors and per-job-class mount tables.

Every bind sends the real path as its source, since microsandbox refuses a
source reached through a symlink.

What a call mounts from the project must lie inside its workdir. The guest can swap
a path for a link at any time, so the check reads the finished mount's `bind` and
never resolves the path a second time. A swap after the check is refused by
microsandbox.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

from microsandbox import HostPermissions, MountConfig, MountKind

from runner import _control as control
from runner._checkpoint import checkpoint
from runner._control import APP_DIR
from runner._errors import ExecutorError, PathOutsideRootError
from runner.calls import LIVE_WRITABLE_DIRS, MountPolicy
from runner.sitetier import objects_path, tier_root

if TYPE_CHECKING:
    from runner._vm.settings import VmSettings
    from runner.calls import JobClass
    from runner.pixi import PixiLayout

GUEST_HOME = "/home/appuser"

# Only `tool_env` puts this on PATH, so a project's own pixi.lock resolution never sees
# it.
TOOLS_BIN = "/opt/tools/.pixi/envs/default/bin"

# Small, since the scratch shadowing the app-owned state directory only hides a name.
APP_DIR_SHADOW_QUOTA_MIB = 16

# Host-side name of a workflow checkout's git directory.
GIT_DIR = ".git"

# How long stop, kill and destroy wait for a guest before the SDK forces it.
STOP_TIMEOUT = 30.0


def guest_env() -> dict[str, str]:
    """Return the whole guest environment for a pixi-backed VM.

    Nothing is inherited from the host.
    """
    return {
        "HOME": GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }


def tool_env() -> dict[str, str]:
    """Return the tool-call VM's whole guest environment.

    It has `TOOLS_BIN` ahead of the PATH.
    """
    return {
        "HOME": "/tmp",  # noqa: S108 guest-side path, not a host tempfile
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
        "MPLBACKEND": "Agg",
        "PATH": f"{TOOLS_BIN}:/usr/local/bin:/usr/bin:/bin",
    }


def workdir_mount(
    host_path: str, quota_mib: int, *, readonly: bool = False
) -> MountConfig:
    """Return a bind of `host_path` onto itself in the guest.

    Read-write unless `readonly`.
    """
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        quota_mib=quota_mib,
        readonly=readonly,
        host_permissions=HostPermissions.MIRROR,
    )


def app_dir_shadow_mount(shadow_dir: Path) -> MountConfig:
    """Return a read-write, non-executable bind of a scratch dir over the app state.

    The state is the app-owned state directory.
    """
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(shadow_dir),
        quota_mib=APP_DIR_SHADOW_QUOTA_MIB,
        noexec=True,
        nosuid=True,
        nodev=True,
        host_permissions=HostPermissions.MIRROR,
    )


def readonly_mount(host_path: str) -> MountConfig:
    """Return a read-only, non-executable bind of `host_path` onto itself.

    The bind is in the guest.
    """
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        readonly=True,
        noexec=True,
        nosuid=True,
        nodev=True,
        host_permissions=HostPermissions.MIRROR,
    )


def cache_mount(
    host_path: str, quota_mib: int, *, readonly: bool = False
) -> MountConfig:
    """Return a quota'd bind of a shared cache directory onto itself.

    It is `readonly` for a cache this VM only reads. Creates `host_path` if missing,
    since microsandbox refuses a bind whose source does not exist.
    """
    Path(host_path).mkdir(parents=True, exist_ok=True)
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        quota_mib=quota_mib,
        readonly=readonly,
        host_permissions=HostPermissions.MIRROR,
    )


def env_store_mounts(envs_dir: str, quota_mib: int) -> dict[str, MountConfig]:
    """Return the shared env store bound read-only, with exec for the envs' binaries."""
    return {envs_dir: cache_mount(envs_dir, quota_mib, readonly=True)}


def isolated_workdir_mounts(
    workdir: str,
    shadow_dir: Path,
    git_dir: str,
    quota_mib: int,
    *,
    readonly: bool = False,
) -> dict[str, MountConfig]:
    """Return the workdir with `.pypsa-app` shadowed and `.git` read-only.

    The guest then cannot plant a git hook.
    """
    return {
        workdir: workdir_mount(workdir, quota_mib, readonly=readonly),
        f"{workdir}/{APP_DIR}": app_dir_shadow_mount(shadow_dir),
        f"{workdir}/{GIT_DIR}": readonly_mount(git_dir),
    }


def download_cache_mounts(
    download_cache_dir: str | None, quota_mib: int
) -> dict[str, MountConfig]:
    """Return the shared download cache mount, empty when the cache is unset."""
    if download_cache_dir is None:
        return {}
    return {
        f"{GUEST_HOME}/.cache": cache_mount(download_cache_dir, quota_mib),
    }


# Room for the run's console log and events file.
_CONTROL_DIR_QUOTA_MIB = 4096


def run_env(settings: VmSettings) -> dict[str, str]:
    """Return the run VM's whole guest environment.

    It is `settings.run_env` under the guest's own keys.
    """
    return {**settings.run_env, **guest_env()}


def make_app_dir_shadow(shadow_root: Path) -> Path:
    """Create and return `<shadow_root>/app_dir`, idempotently."""
    app_dir_shadow = shadow_root / "app_dir"
    app_dir_shadow.mkdir(parents=True, exist_ok=True)
    return app_dir_shadow


def run_volumes(
    workdir: str,
    job_id: str,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    site_tier: str | None,
    shadow_root: Path,
) -> dict[str, MountConfig]:
    """Return the run VM's mount table, guest path to host bind."""
    ctl_dir = str(control.control_dir(workdir, job_id))
    volumes = isolated_workdir_mounts(
        workdir,
        shadow_root / "app_dir",
        f"{workdir}/{GIT_DIR}",
        settings.workdir_quota_mib,
    )
    volumes[ctl_dir] = MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(ctl_dir),
        quota_mib=_CONTROL_DIR_QUOTA_MIB,
        host_permissions=HostPermissions.MIRROR,
    )
    volumes.update(env_store_mounts(pixi.envs_dir, settings.cache_quota_mib))
    if site_tier is not None:
        # One bind, so the plugin's renames out of `tmp` stay on one filesystem.
        volumes[site_tier] = cache_mount(site_tier, settings.cache_quota_mib)
    volumes.update(
        download_cache_mounts(settings.download_cache_dir, settings.cache_quota_mib)
    )
    return volumes


def view_mounts(views: dict[Path, Path]) -> dict[str, MountConfig]:
    """Each view directory bound read-only at its root's own guest path."""
    return {str(root): readonly_mount(str(view)) for root, view in views.items()}


def _inside(mount: MountConfig, cwd: Path, what: str) -> MountConfig:
    """Return `mount`, refusing a bind source that is not strictly below `cwd`."""
    root = cwd.resolve()
    assert mount.bind is not None  # noqa: S101 every constructor here sets it
    source = Path(mount.bind)
    if source == root or not source.is_relative_to(root):
        msg = f"{what} leaves the project directory"
        raise PathOutsideRootError(msg)
    return mount


def tool_volumes(
    cwd: Path,
    shadow_root: Path,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    policy: MountPolicy = MountPolicy(),
    views: dict[Path, Path] | None = None,
) -> dict[str, MountConfig]:
    """Return the tool-call VM's mount table for one call.

    It creates the scratch dirs it binds. `.git` is mounted read-only so the model
    cannot plant a hook the api process would run, and a workdir with no checkout
    yet gets an empty read-only shadow so the guest cannot pre-plant one for a
    later checkout. A read-only workdir has its `.pypsa-app` and `.git` mountpoints
    created host-side, since the guest cannot create them.

    Raises `PathOutsideRootError` when a record path, `.git` or a live-writable
    directory resolves outside `cwd`.
    """
    quota = settings.workdir_quota_mib
    app_dir_shadow = make_app_dir_shadow(shadow_root)
    git_dir = cwd / GIT_DIR
    has_checkout = git_dir.is_dir()
    if not has_checkout:
        git_dir = shadow_root / "git"
        git_dir.mkdir()
    volumes = isolated_workdir_mounts(
        str(cwd),
        app_dir_shadow,
        str(git_dir),
        quota,
        readonly=policy.workdir_readonly,
    )
    if has_checkout:
        _inside(volumes[f"{cwd}/{GIT_DIR}"], cwd, GIT_DIR)
    volumes.update(env_store_mounts(pixi.envs_dir, settings.cache_quota_mib))
    if views:
        volumes.update(view_mounts(views))
    if policy.workdir_readonly:
        for name in (APP_DIR, GIT_DIR):
            with contextlib.suppress(FileExistsError):
                (cwd / name).mkdir()
        for name in LIVE_WRITABLE_DIRS:
            sub = cwd / name
            with contextlib.suppress(FileExistsError):
                sub.mkdir()
            checkpoint("runner.vm.live_dir_binding")
            # Each sub-bind carries the full quota, so total writes can reach ~3x.
            mount = workdir_mount(str(sub), quota)
            msg = f"{name} in the project is not a plain directory"
            # Bind sources resolve host-side, so a symlink becomes an RW host bind.
            if mount.bind != str(cwd.resolve() / name):
                raise PathOutsideRootError(msg)
            if not sub.is_dir():
                raise ExecutorError(msg)
            volumes[str(sub)] = mount
    for record_path in policy.readonly_paths:
        record = _inside(readonly_mount(record_path), cwd, "a network record")
        volumes[str(record.bind)] = record
    return volumes


def dryrun_volumes(
    cwd: Path,
    shadow_root: Path,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    policy: MountPolicy = MountPolicy(),
) -> dict[str, MountConfig]:
    """Return the dry-run VM's mount table.

    It is `tool_volumes` plus the download cache and the store's objects.

    The objects are bound read-only, since a dry-run that could not see them
    would dangle on the symlinks the run VM leaves in the workdir.
    """
    volumes = tool_volumes(
        cwd, shadow_root, pixi=pixi, settings=settings, policy=policy
    )
    volumes.update(
        download_cache_mounts(settings.download_cache_dir, settings.cache_quota_mib)
    )
    objects_dir = objects_path(tier_root(settings.store_dir))
    volumes[objects_dir] = cache_mount(
        objects_dir, settings.cache_quota_mib, readonly=True
    )
    return volumes


def install_volumes(
    *, pixi: PixiLayout, settings: VmSettings
) -> dict[str, MountConfig]:
    """Return the install VM's mount table.

    It has the pixi root read-write and nothing else.
    """
    return {pixi.root: cache_mount(pixi.root, settings.cache_quota_mib)}


def call_volumes(
    job: JobClass,
    cwd: Path,
    shadow_root: Path,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    policy: MountPolicy,
    views: dict[Path, Path] | None = None,
) -> dict[str, MountConfig]:
    """Return the mount table of the call seam's job class.

    It includes `views` only for a tool call.
    """
    if job == "install":
        return install_volumes(pixi=pixi, settings=settings)
    if job == "dryrun":
        return dryrun_volumes(
            cwd,
            shadow_root,
            pixi=pixi,
            settings=settings,
            policy=policy,
        )
    return tool_volumes(
        cwd, shadow_root, pixi=pixi, settings=settings, policy=policy, views=views
    )
