"""Publish a workdir as the next snapshot version."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import gitbundle
from .client import EntryRow, FileRow, Header, part_hashes, put_part
from .rules import matches_any
from .walk import STATE_DIR, Skipped, hash_file, walk

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from .client import Snapshot, SnapshotStore


@dataclass(frozen=True)
class Producer:
    """What caused a snapshot, recorded on its header."""

    cause: str
    run_id: str | None = None
    message_id: str | None = None
    pinned_ref: str | None = None
    origin_url: str | None = None


@dataclass(frozen=True)
class PublishResult:
    version: int | None
    written: bool
    uploaded: int
    merged: bool = False
    conflicts: tuple[str, ...] = ()
    skipped: tuple[Skipped, ...] = ()


def _key(f: FileRow) -> tuple[object, ...]:
    return (f.path, f.hash, f.size, f.mtime_ns, f.mode)


def _entry_key(e: EntryRow) -> tuple[object, ...]:
    # No mtime, a rebuilt folder or link cannot keep the row's.
    return (e.path, e.kind, e.target, e.mode)


def _bundle(workdir: Path, digest: str) -> tuple[str, int, Path]:
    """The bundle of the current refs as `(hash, size, path)`, reusing the last one."""
    state = workdir / STATE_DIR
    path, meta = state / "bundle.git", state / "bundle.json"
    try:
        saved = json.loads(meta.read_text())
        if saved["refs_digest"] == digest and path.is_file():
            return saved["hash"], saved["size"], path
    except (OSError, ValueError, KeyError):
        pass
    gitbundle.create_bundle(workdir, path)
    bundle_hash, size = hash_file(path), path.stat().st_size
    meta.write_text(
        json.dumps({"refs_digest": digest, "hash": bundle_hash, "size": size})
    )
    return bundle_hash, size, path


def _under(path: str, roots: Sequence[str]) -> bool:
    return any(path == k or path.startswith(f"{k}/") for k in roots)


def _ancestors(path: str) -> list[str]:
    """The folders above `path`, nearest last."""
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _conflicts(
    path: str, present: set[str], above: set[str], blockers: set[str]
) -> bool:
    """Whether `path` equals a present path, has one under it (is in `above`, the
    folders above present paths), or sits under a `blockers` path (a file or link,
    which cannot hold children)."""
    return (
        path in present or path in above or any(a in blockers for a in _ancestors(path))
    )


def upload_blob(store: SnapshotStore, digest: str, size: int, source: Path) -> bool:
    """Make the store hold the blob, True when bytes were sent."""
    upload = store.request_upload(digest, size, source=source)
    if upload.state == "present":
        return False
    if upload.state == "single":
        assert upload.url is not None  # noqa: S101
        put_part(upload.url, source, 0, size, digest)
        store.complete_upload(digest, size, None)
        return True
    assert upload.part_size is not None  # noqa: S101
    parts = part_hashes(source, upload.part_size)
    hashes = [h for h, _n in parts]
    urls = store.request_parts(digest, size, hashes)
    offset = 0
    for (part_hash, length), url in zip(parts, urls, strict=True):
        if url is not None:
            put_part(url, source, offset, length, part_hash)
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
) -> PublishResult:
    """Propose the tree from `base` and let the store merge it, or send nothing when
    the tree equals `base`.

    A base row under a `keep_absent` prefix that is not on disk carries into the
    proposal unchanged, for files another site owns. A link under a `held` prefix
    whose blob is not in the tier is proposed without an upload."""
    result = walk(workdir, tier, exclude=exclude)
    walked, entries = result.files, result.entries
    skipped = tuple(result.skipped)
    digest = gitbundle.refs_digest(workdir)
    bundle = _bundle(workdir, digest) if digest else None
    files = [FileRow(w.path, w.hash, w.size, w.mtime_ns, w.mode) for w in walked]
    if base is not None and keep_absent:
        blockers = {f.path for f in files} | {
            e.path for e in entries if e.kind == "link"
        }
        present = blockers | {e.path for e in entries}
        above = {a for p in present for a in _ancestors(p)}
        files += [
            f
            for f in base.files
            if _under(f.path, keep_absent)
            and not matches_any(f.path, exclude)
            and not _conflicts(f.path, present, above, blockers)
        ]
        files.sort(key=lambda f: f.path)
    if (
        base is not None
        and base.header.refs_digest == digest
        and {_key(f) for f in base.files} == {_key(f) for f in files}
        and {_entry_key(e) for e in base.entries} == {_entry_key(e) for e in entries}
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
        bundle_hash=bundle[0] if bundle else None,
        refs_digest=digest,
        origin_url=producer.origin_url or gitbundle.origin_url(workdir),
        pinned_ref=producer.pinned_ref,
        run_id=producer.run_id,
        message_id=producer.message_id,
        cause=producer.cause,
    )
    done = store.publish(header, files, entries)
    return PublishResult(
        done.version,
        done.written,
        uploaded,
        done.merged,
        tuple(done.conflicts),
        skipped,
    )
