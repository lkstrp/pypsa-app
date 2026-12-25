"""Index objects the hub writes into the blob tier next to the database rows.

The tier is self-describing: a fresh hub can rebuild its tables from these.

Pointer index, ``index/pointers/<tier>/<key>.json``::

    {"tier": "public", "key": "<name>", "run_id": "<uuid>" | null,
     "created_at": "<iso8601>",
     "files": [{"path": "<relpath or ''>", "hash": "<sha256>", "size": <int>}]}

Snapshot index, ``projects/<project_id>/snapshots/<version:010d>.json``::

    {"project_id": "<uuid>", "version": <int>, "bundle_hash": "<sha256>" | null,
     "refs_digest": "<sha256>" | null, "origin_url": <str> | null,
     "pinned_ref": <str> | null, "git_sha": "<commit>" | null,
     "tracked_links": {"<relpath>": "<relative to the link's directory>"},
     "base_version": <int>,
     "run_id": "<uuid>" | null,
     "message_id": "<uuid>" | null, "cause": "run|turn|upload|write|backfill",
     "created_at": "<iso8601>",
     "files": [{"path": "<relpath>", "hash": "<sha256>", "size": <int>,
                "mtime_ns": <int> | null, "mode": <int> | null,
                "tracked": <bool>}],
     "entries": [{"path": "<relpath>", "kind": "dir|link",
                  "target": "<relative to the link's directory>" | null,
                  "mtime_ns": <int> | null, "mode": <int> | null}]}

Keys are sorted and files and entries are ordered by path, so equal content
serialises to equal bytes.
"""

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from pypsa_app.backend.services.store.tier import BlobTier


def snapshot_index_key(project_id: uuid.UUID | str, version: int) -> str:
    return f"projects/{project_id}/snapshots/{version:010d}.json"


def pointer_index_key(tier: str, key: str) -> str:
    return f"index/pointers/{tier}/{key}.json"


def _dump(doc: Mapping[str, object]) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def _sorted(files: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return sorted((dict(f) for f in files), key=lambda f: str(f["path"]))


def write_pointer_index(
    blobs: BlobTier,
    tier: str,
    key: str,
    files: Sequence[Mapping[str, object]],
    run_id: uuid.UUID | None,
    created_at: datetime,
) -> None:
    """Write the cache pointer index object for ``key``."""
    doc = {
        "tier": tier,
        "key": key,
        "run_id": None if run_id is None else str(run_id),
        "created_at": created_at.isoformat(),
        "files": _sorted(files),
    }
    blobs.put_bytes(pointer_index_key(tier, key), _dump(doc))


def write_snapshot_index(
    tier: BlobTier,
    header: Mapping[str, object],
    files: Sequence[Mapping[str, object]],
    entries: Sequence[Mapping[str, object]],
) -> None:
    """Write a snapshot index object, ``header`` carrying the header fields."""
    doc = {**header, "files": _sorted(files), "entries": _sorted(entries)}
    key = snapshot_index_key(str(header["project_id"]), int(str(header["version"])))
    tier.put_bytes(key, _dump(doc))


@dataclass(frozen=True)
class IndexFile:
    """One file entry of an index object."""

    path: str
    hash: str
    size: int
    mtime_ns: int | None = None
    mode: int | None = None
    tracked: bool = False


@dataclass(frozen=True)
class IndexEntry:
    """One folder or link entry of a snapshot index object."""

    path: str
    kind: str
    target: str | None = None
    mtime_ns: int | None = None
    mode: int | None = None


@dataclass(frozen=True)
class PointerDoc:
    """A parsed pointer index object."""

    tier: str
    key: str
    run_id: uuid.UUID | None
    created_at: datetime
    files: list[IndexFile]


@dataclass(frozen=True)
class SnapshotDoc:
    """A parsed snapshot index object."""

    project_id: uuid.UUID
    version: int
    bundle_hash: str | None
    refs_digest: str | None
    origin_url: str | None
    pinned_ref: str | None
    git_sha: str | None
    tracked_links: dict[str, str]
    base_version: int
    run_id: uuid.UUID | None
    message_id: uuid.UUID | None
    cause: str
    created_at: datetime
    files: list[IndexFile]
    entries: list[IndexEntry]


def _opt_uuid(value: object) -> uuid.UUID | None:
    return None if value is None else uuid.UUID(str(value))


def _opt_int(value: object) -> int | None:
    return None if value is None else int(str(value))


def _opt_str(value: object) -> str | None:
    return None if value is None else str(value)


def _bool(value: object) -> bool:
    if not isinstance(value, bool):
        msg = f"{value!r} is not a boolean"
        raise TypeError(msg)
    return value


def _links(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        msg = "tracked_links is not an object"
        raise TypeError(msg)
    return {str(path): str(target) for path, target in raw.items()}


def _utc_naive(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _files(
    raw: object, seen: set[str] | None = None, *, snapshot: bool = False
) -> list[IndexFile]:
    if not isinstance(raw, list):
        msg = "files is not a list"
        raise TypeError(msg)
    seen = set() if seen is None else seen
    files: list[IndexFile] = []
    for f in raw:
        file = IndexFile(
            path=str(f["path"]),
            hash=str(f["hash"]),
            size=int(f["size"]),
            mtime_ns=_opt_int(f.get("mtime_ns")),
            mode=_opt_int(f.get("mode")),
            tracked=_bool(f["tracked"]) if snapshot else False,
        )
        if file.size < 0:
            msg = f"negative size for {file.path!r}"
            raise ValueError(msg)
        if file.path in seen:
            msg = f"repeated path {file.path!r}"
            raise ValueError(msg)
        seen.add(file.path)
        files.append(file)
    return files


def _entries(raw: object, seen: set[str] | None = None) -> list[IndexEntry]:
    if not isinstance(raw, list):
        msg = "entries is not a list"
        raise TypeError(msg)
    seen = set() if seen is None else seen
    entries: list[IndexEntry] = []
    for e in raw:
        entry = IndexEntry(
            path=str(e["path"]),
            kind=str(e["kind"]),
            target=_opt_str(e.get("target")),
            mtime_ns=_opt_int(e.get("mtime_ns")),
            mode=_opt_int(e.get("mode")),
        )
        if entry.kind not in ("dir", "link"):
            msg = f"unknown entry kind {entry.kind!r}"
            raise ValueError(msg)
        if (entry.kind == "link") != (entry.target is not None):
            msg = f"entry {entry.path!r} of kind {entry.kind} has a bad target"
            raise ValueError(msg)
        if entry.path in seen:
            msg = f"repeated path {entry.path!r}"
            raise ValueError(msg)
        seen.add(entry.path)
        entries.append(entry)
    return entries


def parse_pointer_index(data: bytes) -> PointerDoc:
    """Parse a pointer index object, raising ``ValueError`` when it is malformed."""
    try:
        doc = json.loads(data)
        return PointerDoc(
            tier=str(doc["tier"]),
            key=str(doc["key"]),
            run_id=_opt_uuid(doc.get("run_id")),
            created_at=_utc_naive(doc["created_at"]),
            files=_files(doc["files"]),
        )
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError(str(exc)) from exc


def parse_snapshot_index(data: bytes) -> SnapshotDoc:
    """Parse a snapshot index object, raising ``ValueError`` when it is malformed."""
    try:
        doc = json.loads(data)
        seen: set[str] = set()
        return SnapshotDoc(
            project_id=uuid.UUID(str(doc["project_id"])),
            version=int(doc["version"]),
            bundle_hash=_opt_str(doc.get("bundle_hash")),
            refs_digest=_opt_str(doc.get("refs_digest")),
            origin_url=_opt_str(doc.get("origin_url")),
            pinned_ref=_opt_str(doc.get("pinned_ref")),
            git_sha=_opt_str(doc["git_sha"]),
            tracked_links=_links(doc["tracked_links"]),
            base_version=int(doc["base_version"]),
            run_id=_opt_uuid(doc.get("run_id")),
            message_id=_opt_uuid(doc.get("message_id")),
            cause=str(doc["cause"]),
            created_at=_utc_naive(doc["created_at"]),
            files=_files(doc["files"], seen, snapshot=True),
            entries=_entries(doc.get("entries", []), seen),
        )
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError(str(exc)) from exc
