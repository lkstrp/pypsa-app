"""Index objects the hub writes into the blob tier next to the database rows.

The tier is self-describing: a fresh hub can rebuild its tables from these.

Pointer index, ``index/pointers/<tier>/<key>.json``::

    {"tier": "public", "key": "<name>", "run_id": "<uuid>" | null,
     "created_at": "<iso8601>",
     "files": [{"path": "<relpath or ''>", "hash": "<sha256>", "size": <int>}]}

Snapshot index, ``projects/<project_id>/snapshots/<version:010d>.json``::

    {"project_id": "<uuid>", "version": <int>, "bundle_hash": "<sha256>" | null,
     "refs_digest": "<sha256>" | null, "origin_url": <str> | null,
     "pinned_ref": <str> | null, "base_version": <int>,
     "run_id": "<uuid>" | null,
     "message_id": "<uuid>" | null, "cause": "run|turn|upload|write|backfill",
     "created_at": "<iso8601>",
     "files": [{"path": "<relpath>", "hash": "<sha256>", "size": <int>,
                "mtime_ns": <int> | null, "mode": <int> | null}],
     "entries": [{"path": "<relpath>", "kind": "dir|link",
                  "target": "<relative to the link's directory>" | null,
                  "mtime_ns": <int> | null, "mode": <int> | null}]}

Keys are sorted and files and entries are ordered by path, so equal content
serialises to equal bytes.
"""

import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime

from pypsa_app.backend.services.store.tier import BlobTier


def snapshot_index_key(project_id: uuid.UUID | str, version: int) -> str:
    return f"projects/{project_id}/snapshots/{version:010d}.json"


def pointer_index_key(tier: str, key: str) -> str:
    return f"index/pointers/{tier}/{key}.json"


def _dump(doc: Mapping[str, object]) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def _iso(value: datetime) -> str:
    return value.isoformat()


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
        "created_at": _iso(created_at),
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
