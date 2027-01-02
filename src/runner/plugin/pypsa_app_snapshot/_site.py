"""The cluster-side steps around a run: materialise, propose and deliver.

`propose` writes `<control>/proposal.json` and the new blobs into the tier with no
network call. `deliver` sends them to the hub, and the proposal file stays
until that succeeds as the pending marker.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sys
from dataclasses import asdict, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from ._client import EntryRow, FileRow, Header, Snapshot
from ._materialise import materialise
from ._publish import meets_held, upload_blob
from ._rules import matches_any
from ._side_by_side import side_by_side
from ._walk import STATE_DIR, tier_object, walk

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ._client import SnapshotStore

PROPOSAL = "proposal.json"
DELIVERED = "delivered.json"
_MARKER = STATE_DIR / "snapshot.json"
_BASE = STATE_DIR / "base.json"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def materialise_site(
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    lazy: Sequence[str] = (),
    jobs: int = 8,
) -> int:
    """Bring `workdir` to the project's current snapshot and return its version.

    No `.git` is restored on a site. The version is 0 when there is no snapshot.
    """
    snapshot = store.snapshot(None)
    if snapshot is None:
        _write_json(workdir / _MARKER, {"version": 0})
        (workdir / _BASE).unlink(missing_ok=True)
        return 0

    def progress(done: int, total: int) -> None:
        print(f"materialise: fetched {done}/{total}", flush=True)  # noqa: T201

    done = materialise(
        replace(snapshot, header=replace(snapshot.header, bundle_hash=None)),
        workdir,
        tier,
        store,
        progress=progress,
        jobs=jobs,
        lazy=lambda r: matches_any(r.path, lazy),
        prune="known",
    )
    # The proposal names the refused entries as held, so the hub keeps its rows there
    # instead of reading the workdir's stand-in as the run's change.
    refused = sorted(done.refused)
    _write_json(
        workdir / _BASE,
        {
            "header": asdict(snapshot.header),
            "files": [asdict(f) for f in snapshot.files],
            "entries": [asdict(e) for e in snapshot.entries],
            "held": refused,
        },
    )
    if refused:
        _write_json(workdir / _MARKER, {"version": snapshot.header.version})
    return snapshot.header.version or 0


def _base(workdir: Path) -> tuple[Snapshot, list[str]] | None:
    """Return the snapshot materialise started from and the paths it could not restore.

    The result is None when the marker says 0 or no snapshot was saved.
    """
    marker = _read_json(workdir / _MARKER)
    saved = _read_json(workdir / _BASE)
    if not marker or not marker["version"] or saved is None:
        return None
    header = Header(**saved["header"])
    if header.version != marker["version"]:
        return None
    snapshot = Snapshot(
        header,
        [FileRow(**f) for f in saved["files"]],
        [EntryRow(**e) for e in saved.get("entries", [])],
    )
    return snapshot, list(saved.get("held", []))


def _into_tier(source: Path, dest: Path) -> None:
    """Hardlink `source` to `dest`, copying when they sit on different devices."""
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, dest)
    except FileExistsError:
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        tmp = dest.with_name(f".copy-{os.getpid()}-{dest.name}")
        try:
            shutil.copyfile(source, tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)


def propose(
    workdir: Path,
    tier: Path,
    control: Path,
    *,
    run_id: str,
    project_id: str,
    exclude: Sequence[str] = (),
) -> Path:
    """Write the proposal for the workdir's tree and put its new blobs into the tier.

    What lies at or under a path materialise could not restore is no run output,
    so the proposal leaves it out and names the path as held. A file or link above
    such a path would sit over the hub's rows there, so it is left out too.
    """
    saved = _base(workdir)
    base, held = saved or (None, [])
    result = walk(workdir, tier, exclude=exclude)

    def is_held(path: str) -> bool:
        return meets_held(path, held)

    walked = [w for w in result.files if not is_held(w.path)]
    entries = [e for e in result.entries if not is_held(e.path)]
    skipped = [k for k in result.skipped if not is_held(k.path)]
    known = {f.hash for f in base.files} if base else set()
    for w in walked:
        # A lazy link whose blob left the tier has no bytes to put back.
        if w.source.exists():
            _into_tier(w.source, tier_object(tier, w.hash))

    header = base.header if base else None
    blobs = {w.hash: w.size for w in walked if w.hash not in known}
    document = {
        "project_id": project_id,
        "run_id": run_id,
        "base_version": header.version or 0 if header else 0,
        "files": [
            {
                "path": w.path,
                "hash": w.hash,
                "size": w.size,
                "mtime_ns": w.mtime_ns,
                "mode": w.mode,
            }
            for w in walked
        ],
        "entries": [asdict(e) for e in entries],
        "skipped": [asdict(k) for k in skipped],
        "held": held,
        "blobs": [{"hash": h, "size": blobs[h]} for h in sorted(blobs)],
    }
    path = control / PROPOSAL
    _write_json(path, document)
    return path


def deliver(
    control: Path, tier: Path, store: SnapshotStore, *, jobs: int = 8
) -> dict[str, Any]:
    """Upload the proposal's blobs and post it, then mark it delivered.

    Returns `{}` when no proposal is pending, and any failure leaves it pending.
    """
    path = control / PROPOSAL
    document: dict[str, Any] | None = _read_json(path)
    if document is None:
        return {}

    def progress(done: int, total: int) -> None:
        print(f"deliver: sent {done}/{total}", flush=True)  # noqa: T201

    uploads = {
        b["hash"]: partial(
            upload_blob,
            store,
            b["hash"],
            b["size"],
            tier_object(tier, b["hash"]),
            retry=True,
        )
        for b in document["blobs"]
    }
    side_by_side(uploads, jobs, progress)
    header = Header(
        version=None,
        base_version=document["base_version"],
        run_id=document["run_id"],
        cause="run",
    )
    files = [FileRow(**f) for f in document["files"]]
    entries = [EntryRow(**e) for e in document["entries"]]
    done = store.publish(header, files, entries, held=document.get("held", []))
    document |= {
        "version": done.version,
        "written": done.written,
        "merged": done.merged,
        "conflicts": done.conflicts,
    }
    _write_json(control / DELIVERED, document)
    path.unlink()
    print(f"deliver: version {done.version}", file=sys.stdout, flush=True)  # noqa: T201
    return document
