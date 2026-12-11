"""Shared helpers of the snapshot materialise tests."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

from runner.plugin.pypsa_app_snapshot import materialise, publish
from runner.plugin.pypsa_app_snapshot.publish import Producer

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore

SECOND = 10**9


def put(workdir: Path, rel: str, data: bytes, mtime_s: int, mode: int = 0o644) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    os.utime(path, ns=(mtime_s * SECOND,) * 2)


def git(workdir: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=workdir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


REGISTERED = {"prune": "none", "keep_local": True}


def _two_versions(
    tmp_path: Path, store: HttpStore, files: dict[str, bytes]
) -> tuple[Path, Path, Path, object]:
    """Publish `files` as a first version, materialise it with the registered
    arguments, and return the source, workdir, tier and first snapshot."""
    src = tmp_path / "src"
    for rel, data in files.items():
        put(src, rel, data, 1_600_000_001)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    first = store.snapshot(None)
    assert first is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(first, work, tier, store, copy_if=lambda _r: True, **REGISTERED)
    return src, work, tier, first


def _linked_repo(src: Path, links: dict[str, str]) -> None:
    (src / "config").mkdir(parents=True)
    git(src, "init", "-q", "-b", "main")
    (src / "config/base.yaml").write_text("scenario: a\n")
    for rel, target in links.items():
        (src / rel).symlink_to(target)
    git(src, "add", "config")
    git(src, "commit", "-qm", "init")
