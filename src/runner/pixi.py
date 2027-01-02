"""The pixi version the app pins, its asset source and the lock hash.

Covers the pixi version the app pins, where its release assets are downloaded
from, and the lock hash that identifies an installed environment.

Assets are named `pixi-<arch>-unknown-linux-musl.tar.gz` under `<base>/v<version>/`.

`PIXI_VERSION` is bumped by hand together with the pixi image tag in the root
`Dockerfile` and the tarball checksum in the checks workflow, which the tests keep
equal.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from runner._errors import EnvInstallError
from runner.plugin.pypsa_app_snapshot import NOT_THERE, open_parent, open_regular

if TYPE_CHECKING:
    from collections.abc import Collection

__all__ = [
    "ENV_READY_FILE",
    "LOCK_FILES",
    "PIXI_RELEASE_BASE",
    "PIXI_VERSION",
    "REASON_NO_LOCKFILE",
    "EnvSnapshot",
    "PixiLayout",
    "lock_hash",
    "read_env",
]

PIXI_VERSION = "0.84.2"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"

# The lock and manifest files, hashed first and in this order.
LOCK_FILES: tuple[str, ...] = ("pixi.lock", "pixi.toml", "pyproject.toml")
ENV_READY_FILE = "ready"
REASON_NO_LOCKFILE = (
    "the workflow has no pixi.lock; environments are installed from the lockfile only"
)


_WORKSPACE_KEYS = ("dependencies", "pypi-dependencies")
_PACKAGE_KEYS = ("host-dependencies", "build-dependencies", "run-dependencies")
# The manifest tables scanned for path dependencies, as key paths from the
# manifest root ("*" matches every sub-table), each with the keys read there.
_PATH_DEP_TABLES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    ((), _WORKSPACE_KEYS),
    (("feature", "*"), _WORKSPACE_KEYS),
    (("target", "*"), _WORKSPACE_KEYS),
    (("feature", "*", "target", "*"), _WORKSPACE_KEYS),
    (("package",), _PACKAGE_KEYS),
    (("package", "target", "*"), _PACKAGE_KEYS),
)
_SKIPPED_DIRS = frozenset({"__pycache__"})


class EnvFile(BaseModel):
    """One file of the environment: workdir-relative name, bytes, file mode."""

    model_config = ConfigDict(frozen=True)

    name: str
    data: bytes
    mode: int


class EnvSnapshot(BaseModel):
    """The files that define an environment, read once, with their digest.

    `files` lists the lock files first, then the sorted path-dependency files.
    `digest` is the lock hash of exactly these bytes.
    """

    model_config = ConfigDict(frozen=True)

    workdir: Path
    digest: str
    files: tuple[EnvFile, ...]

    @property
    def manifest(self) -> str:
        """The pixi manifest's name: `pixi.toml` if shipped, else `pyproject.toml`."""
        return _manifest_name({f.name for f in self.files})


def _manifest_name(names: Collection[str]) -> str:
    """`pixi.toml` if present among `names`, else `pyproject.toml`."""
    return "pixi.toml" if "pixi.toml" in names else "pyproject.toml"


def lock_hash(workdir: Path) -> str | None:
    """Return the environment's lock hash, `None` without a `pixi.lock`.

    Raises `EnvInstallError` as `read_env` does.
    """
    return snap.digest if (snap := read_env(workdir)) else None


def read_env(workdir: Path) -> EnvSnapshot | None:
    """Read the files that define the environment, `None` without a `pixi.lock`.

    Raises `EnvInstallError` on a symlink or a path dependency outside the
    workdir, since these files land in a store other runs share.
    """
    lock = workdir / "pixi.lock"
    if not (lock.is_file() or lock.is_symlink()):
        return None
    files: list[EnvFile] = []
    for name in LOCK_FILES:
        if (workdir / name).is_symlink():
            msg = f"{name} in the workflow is a symlink; refusing to install from it"
            raise EnvInstallError(msg)
        if (workdir / name).is_file():
            files.append(_read_file(workdir, name))
    by_name = {f.name: f for f in files}
    manifest = by_name.get(_manifest_name(by_name))
    root = workdir.resolve()
    extra: set[str] = set()
    if manifest is not None:
        for dep in _path_deps(manifest.name, manifest.data):
            extra.update(_dep_files(workdir, root, dep))
    read = {f.name for f in files}
    files.extend(_read_file(workdir, name) for name in sorted(extra - read))
    listing = "".join(
        f"{hashlib.sha256(f.data).hexdigest()}  {f.name}\n" for f in files
    )
    return EnvSnapshot(
        workdir=workdir,
        digest=hashlib.sha256(listing.encode()).hexdigest(),
        files=tuple(files),
    )


def _read_file(workdir: Path, name: str) -> EnvFile:
    """Open `name` once; its bytes and mode come from that one descriptor."""
    try:
        with (
            open_parent(workdir, name) as (folder, leaf),
            open_regular(leaf, dir_fd=folder) as fh,
        ):
            mode = stat.S_IMODE(os.fstat(fh.fileno()).st_mode)
            return EnvFile(name=name, data=fh.read(), mode=mode)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        msg = f"{name} in the workflow changed while it was read; refusing to install"
        raise EnvInstallError(msg) from exc


def _path_deps(name: str, data: bytes) -> list[str]:
    """Return the `path` of every local dependency the pixi manifest declares.

    Reads `dependencies` and `pypi-dependencies` of the root, `feature.*` and
    their `target.*` tables, and the host, build and run dependencies of
    `package` and `package.target.*`, as `_PATH_DEP_TABLES` lists them.
    """
    manifest = _pixi_manifest(name, data)
    paths: list[str] = []
    for where, keys in _PATH_DEP_TABLES:
        for table in _tables_at(manifest, where):
            for key in keys:
                deps = table.get(key)
                if not isinstance(deps, dict):
                    continue
                paths.extend(
                    spec["path"]
                    for spec in deps.values()
                    if isinstance(spec, dict) and isinstance(spec.get("path"), str)
                )
    return paths


def _tables_at(table: dict[str, Any], where: tuple[str, ...]) -> list[dict[str, Any]]:
    """Return the tables at key path `where`, `*` matching every sub-table."""
    tables = [table]
    for step in where:
        found: list[Any] = []
        for t in tables:
            found.extend(t.values() if step == "*" else [t.get(step)])
        tables = [t for t in found if isinstance(t, dict)]
    return tables


def _pixi_manifest(name: str, raw: bytes) -> dict[str, Any]:
    """`pixi.toml`, else `[tool.pixi]` of `pyproject.toml`, from the bytes read."""
    try:
        data = tomllib.loads(raw.decode())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        msg = f"{name} in the workflow is not valid TOML: {exc}"
        raise EnvInstallError(msg) from exc
    if name == "pixi.toml":
        return data
    tool = data.get("tool")
    pixi = tool.get("pixi") if isinstance(tool, dict) else None
    return pixi if isinstance(pixi, dict) else {}


def _dep_files(workdir: Path, root: Path, dep: str) -> list[str]:
    """Return the files under path dependency `dep`, relative to `workdir`.

    A dependency on the workdir itself adds nothing: its manifest already ships.
    """
    if PurePosixPath(dep).is_absolute() or Path(dep).is_absolute():
        msg = f"path dependency {dep!r} is absolute; refusing to install from it"
        raise EnvInstallError(msg)
    norm = os.path.normpath(dep)
    if norm == os.pardir or norm.startswith(os.pardir + os.sep):
        msg = f"path dependency {dep!r} leaves the workflow; refusing to install"
        raise EnvInstallError(msg)
    if norm == os.curdir:
        return []
    base = root / norm
    if (workdir / dep).resolve() != base:
        msg = f"path dependency {dep!r} passes a symlink; refusing to install from it"
        raise EnvInstallError(msg)
    if not base.exists():
        return []
    if not base.is_dir():
        return [_regular(base, root)]
    found: list[str] = []
    for current, dirs, names in os.walk(base):
        here = Path(current)
        dirs[:] = [d for d in dirs if d not in _SKIPPED_DIRS and not d.startswith(".")]
        for name in dirs:
            if (here / name).is_symlink():
                _regular(here / name, root)
        found.extend(_regular(here / n, root) for n in names)
    return found


def _regular(path: Path, root: Path) -> str:
    """`path` relative to `root`, refused unless it is a regular file."""
    rel = path.relative_to(root).as_posix()
    if path.is_symlink():
        msg = f"{rel} in the workflow is a symlink; refusing to install from it"
        raise EnvInstallError(msg)
    if not path.is_file():
        msg = f"{rel} in the workflow is not a regular file; refusing to install"
        raise EnvInstallError(msg)
    return rel


class PixiLayout(BaseModel):
    """Where the pixi package cache and the shared environments live.

    `cache_dir` holds pixi's package cache, `envs_dir` one environment per
    lock hash. Both sit under `root`.
    """

    model_config = ConfigDict(frozen=True)

    root: str
    cache_dir: str
    envs_dir: str

    @classmethod
    def from_root(cls, root: str) -> PixiLayout:
        return cls(root=root, cache_dir=f"{root}/cache", envs_dir=f"{root}/envs")
