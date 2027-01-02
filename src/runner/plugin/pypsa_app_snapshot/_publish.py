"""Publish a workdir as the next snapshot version."""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from . import _gitbundle as gitbundle
from ._client import EntryRow, FileRow, Header, part_hashes, put_part
from ._materialise import ensure_bundle
from ._walk import STATE_DIR, Skipped, hash_file, tier_object, walk

if TYPE_CHECKING:
    from collections.abc import Sequence
    from contextlib import AbstractContextManager
    from pathlib import Path

    from ._client import Snapshot, SnapshotStore


@dataclass(frozen=True)
class Producer:
    """What caused a snapshot, recorded on its header."""

    cause: str
    run_id: str | None = None
    pinned_ref: str | None = None
    origin_url: str | None = None


@dataclass(frozen=True)
class GitBase:
    """The template's pinned commit and the bundle that already stores it."""

    commit: str
    bundle_hash: str
    refs_digest: str


@dataclass(frozen=True)
class PublishResult:
    version: int | None
    written: bool
    uploaded: int
    merged: bool = False
    conflicts: tuple[str, ...] = ()
    skipped: tuple[Skipped, ...] = ()


def _key(f: FileRow) -> tuple[object, ...]:
    return (f.path, f.hash, f.size, f.mtime_ns, f.mode, f.tracked)


def _entry_key(e: EntryRow) -> tuple[object, ...]:
    # No mtime, a rebuilt folder or link cannot keep the row's.
    return (e.path, e.kind, e.target, e.mode)


def _bundle_files(workdir: Path) -> tuple[Path, Path]:
    """Return where the last bundle and what it was made from are kept."""
    state = workdir / STATE_DIR
    return state / "bundle.git", state / "bundle.json"


def _saved_bundle(
    workdir: Path, digest: str, git_base: GitBase | None
) -> tuple[str, int, Path] | None:
    """Return the last bundle, None when it is of other refs or another base."""
    path, meta = _bundle_files(workdir)
    base = git_base.bundle_hash if git_base else None
    try:
        saved = json.loads(meta.read_text())
        if (saved["refs_digest"], saved["base"]) == (digest, base) and path.is_file():
            return saved["hash"], saved["size"], path
    except (OSError, ValueError, KeyError):
        pass
    return None


def _fetch_base(
    workdir: Path, git_base: GitBase, tier: Path, store: SnapshotStore
) -> None:
    """Download the base's bundle when `_bundle` is going to compare with it."""
    digest = gitbundle.refs_digest(workdir)
    if (
        digest
        and digest != git_base.refs_digest
        and _saved_bundle(workdir, digest, git_base) is None
        and gitbundle.has_commit(workdir, git_base.commit)
    ):
        ensure_bundle(store, tier, git_base.bundle_hash)


def _bundle(
    workdir: Path,
    digest: str,
    git_base: GitBase | None,
    tier: Path,
    store: SnapshotStore,
) -> tuple[str, int, Path]:
    """Return the bundle of the current refs as `(hash, size, path)`.

    The last one is reused when the refs and the base are the same.
    """
    saved = _saved_bundle(workdir, digest, git_base)
    if saved is not None:
        return saved
    path, meta = _bundle_files(workdir)
    base = git_base.bundle_hash if git_base else None
    if git_base is not None and _fits(workdir, git_base, tier, store):
        gitbundle.create_thin_bundle(workdir, path, git_base.commit)
    else:
        gitbundle.create_bundle(workdir, path)
    bundle_hash, size = hash_file(path), path.stat().st_size
    meta.write_text(
        json.dumps(
            {"refs_digest": digest, "base": base, "hash": bundle_hash, "size": size}
        )
    )
    return bundle_hash, size, path


def _fits(workdir: Path, base: GitBase, tier: Path, store: SnapshotStore) -> bool:
    """Whether the base's bundle holds all the workdir has from the pin down.

    A deepened repository has parents of the pin that the base lacks and a thin
    bundle would leave out.
    """
    if not gitbundle.has_commit(workdir, base.commit):
        return False
    ensure_bundle(store, tier, base.bundle_hash)
    held = gitbundle.bundle_shallow_shas(workdir, tier_object(tier, base.bundle_hash))
    return gitbundle.shallow_shas(workdir) == held


def _under(path: str, roots: Sequence[str]) -> bool:
    return any(path == k or path.startswith(f"{k}/") for k in roots)


def meets_held(path: str, held: Sequence[str]) -> bool:
    """Say whether `path` lies at, under or above a held path.

    A row there is the hub's, or would sit over the hub's rows.
    """
    return any(
        path == h or path.startswith(f"{h}/") or h.startswith(f"{path}/") for h in held
    )


def upload_blob(
    store: SnapshotStore,
    digest: str,
    size: int,
    source: Path,
    *,
    retry: bool = False,
) -> bool:
    """Make the store hold the blob, True when bytes were sent."""
    upload = store.request_upload(digest, size, source=source)
    if upload.state == "present":
        return False
    if upload.state == "single":
        assert upload.url is not None  # noqa: S101
        put_part(upload.url, source, 0, size, digest, retry=retry)
        store.complete_upload(digest, size, None)
        return True
    assert upload.part_size is not None  # noqa: S101
    parts = part_hashes(source, upload.part_size)
    hashes = [h for h, _n in parts]
    urls = store.request_parts(digest, size, hashes)
    offset = 0
    for (part_hash, length), url in zip(parts, urls, strict=True):
        if url is not None:
            put_part(url, source, offset, length, part_hash, retry=retry)
        offset += length
    store.complete_upload(digest, size, hashes)
    return True


def publish(  # noqa: PLR0913 the options are keyword-only
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    base: Snapshot | None,
    producer: Producer,
    exclude: Sequence[str] = (),
    keep_absent: Sequence[str] = (),
    held: Sequence[str] = (),
    refused: Sequence[str] = (),
    git_base: GitBase | None = None,
    history_ref: str | None = None,
    reading: AbstractContextManager[None] | None = None,
) -> PublishResult:
    """Propose the tree from `base` and let the store merge it.

    Nothing is sent when the tree and its tracked flags equal those of `base`.

    A base row under a `keep_absent` prefix that is not on disk carries into the
    proposal unchanged, for files another site owns. A link under a `held` prefix
    whose blob is not in the tier is proposed without an upload. What lies at or
    under a `refused` path, one materialise could not restore, or above it, is left
    out and the path named as held, so the store keeps its own rows there.

    With a `git_base` the bundle holds only what the project added to it, and a
    project that added nothing names the base's bundle.

    The snapshot records the commit of `history_ref`, of HEAD without that ref.
    `reading` is entered while the files and git state are read, not for the upload.
    """
    if git_base is not None:
        # Ahead of `reading`, which is not to be held for a download.
        _fetch_base(workdir, git_base, tier, store)
    with reading or contextlib.nullcontext():
        result = walk(workdir, tier, exclude=exclude)
        walked = [w for w in result.files if not meets_held(w.path, refused)]
        entries = [e for e in result.entries if not meets_held(e.path, refused)]
        skipped = tuple(k for k in result.skipped if not meets_held(k.path, refused))
        digest = gitbundle.refs_digest(workdir)
        bundle = bundle_hash = None
        if digest and git_base and git_base.refs_digest == digest:
            bundle_hash = git_base.bundle_hash
        elif digest:
            bundle = _bundle(workdir, digest, git_base, tier, store)
            bundle_hash = bundle[0]
        files = [FileRow(w.path, w.hash, w.size, w.mtime_ns, w.mode) for w in walked]
        if base is not None and keep_absent:
            present = {f.path for f in files}
            files += [
                f
                for f in base.files
                if f.path not in present
                and _under(f.path, keep_absent)
                and not meets_held(f.path, refused)
            ]
            files.sort(key=lambda f: f.path)
        state = gitbundle.head_state(workdir, history_ref)
        tracked = state.tracked if state else frozenset()
    files = [replace(f, tracked=f.path in tracked) for f in files]
    if (
        base is not None
        and base.header.refs_digest == digest
        and {_key(f) for f in base.files if not meets_held(f.path, refused)}
        == {_key(f) for f in files}
        and {_entry_key(e) for e in base.entries if not meets_held(e.path, refused)}
        == {_entry_key(e) for e in entries}
    ):
        return PublishResult(
            base.header.version, written=False, uploaded=0, skipped=skipped
        )

    blobs = {
        w.hash: (w.size, w.source)
        for w in walked
        if not (_under(w.path, held) and not w.source.exists())
    }
    if bundle:
        blobs[bundle[0]] = (bundle[1], bundle[2])
    uploaded = sum(
        upload_blob(store, digest_, size, source)
        for digest_, (size, source) in sorted(blobs.items())
    )
    header = Header(
        version=None,
        base_version=0 if base is None else base.header.version or 0,
        bundle_hash=bundle_hash,
        refs_digest=digest,
        origin_url=producer.origin_url or gitbundle.origin_url(workdir),
        pinned_ref=producer.pinned_ref,
        git_sha=state.sha if state else None,
        tracked_links=state.links if state else {},
        run_id=producer.run_id,
        cause=producer.cause,
    )
    done = store.publish(header, files, entries, held=list(refused))
    return PublishResult(
        done.version,
        done.written,
        uploaded,
        done.merged,
        tuple(done.conflicts),
        skipped,
    )
