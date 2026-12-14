"""Builders for the site sweep tests: aged objects, envs and workdirs, tier blobs.

Every builder takes `now` from the caller, based on `time.time()` plus an offset,
as `os.utime` cannot set `st_ctime` and a fixed date goes stale.
"""

from __future__ import annotations

import hashlib
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

DAY = 86400


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tier_blob(root: Path, data: bytes, *, shard: str | None = None) -> Path:
    """`data` as a tier object under `<root>/.cache/objects/`."""
    digest = sha(data)
    path = root / ".cache" / "objects" / (shard or digest[:2]) / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def age(path: Path, days: float = 30, *, now: float) -> None:
    """Set the times of `path` and everything under it to `days` before `now`."""
    when = now - days * DAY
    for p in [path, *path.rglob("*")]:
        os.utime(p, (when, when), follow_symlinks=False)


def env(envs: Path, name: str, age_days: float, *, now: float) -> str:
    """An env dir named by the digest of `name` whose ready file is `age_days` old."""
    digest = sha(name.encode())
    ready = envs / digest / "ready"
    ready.parent.mkdir(parents=True)
    ready.write_text("")
    when = now - age_days * DAY
    os.utime(ready, (when, when))
    return digest


def workdir(
    root: Path,
    name: str,
    *,
    now: float,
    age_days: float = 30,
    size: int = 1,
    file: str = "data",
    exit_code: str | None = None,
    run: bool = False,
) -> Path:
    """A workdir under `root` aged `age_days`; `run` adds a run control dir.

    The control dir carries an `exitcode` file when `exit_code` is given, so
    without one the run reads as live.
    """
    wd = root / name
    wd.mkdir(parents=True)
    (wd / file).write_bytes(b"x" * size)
    if run:
        ctl = wd / ".pypsa-app/runs/job1"
        ctl.mkdir(parents=True)
        if exit_code is not None:
            (ctl / "exitcode").write_text(exit_code)
    age(wd, age_days, now=now)
    return wd
