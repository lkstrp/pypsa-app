"""SQLite store for the app's context graph definitions, one per graph hash."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

if TYPE_CHECKING:
    import builtins
    from collections.abc import Iterable

    from console.store.db import Database


class GraphFieldModel(BaseModel):
    """A fields model a node accepts or reports, by name."""

    name: str
    fields: list[str]


class GraphNode(BaseModel):
    """One node as declared, `model` being what it resolved to at the fetch."""

    id: str
    kind: Literal["interactive", "autonomous", "job"]
    entry: bool
    title: str | None
    description: str
    tier: str | None
    model: str | None
    accepts: GraphFieldModel | None
    report: GraphFieldModel | None
    facts: list[str]
    writes: list[str]
    tools: list[str]
    prose: str | None


class GraphEdge(BaseModel):
    """One edge, `blocking` being None on a `next` edge."""

    source: str
    target: str
    type: Literal["next", "spawn"]
    condition: str | None
    blocking: bool | None


class GraphDefinition(BaseModel):
    """The graph an app build loaded, its `hash` leaving out each node's `model`."""

    hash: str
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class GraphVersion(BaseModel):
    """A stored definition: when spans showed it and how large it is."""

    hash: str
    first_seen: datetime
    last_seen: datetime
    nodes: int
    edges: int


def _time(ns: int) -> datetime:
    return datetime.fromtimestamp(ns / 1_000_000_000, tz=UTC)


class GraphStore:
    """Graph definitions in the shared database, which retention never deletes."""

    def __init__(self, db: Database) -> None:
        self._lock = db.lock
        self._conn = db.conn

    def put(self, definition: GraphDefinition, now_ns: int) -> None:
        """Store `definition` under its hash, leaving a held one's times to `touch`."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO graph_definitions "
                "(hash, definition, first_seen_ns, last_seen_ns) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(hash) DO UPDATE SET definition = excluded.definition",
                (definition.hash, definition.model_dump_json(), now_ns, now_ns),
            )
            self._conn.commit()

    def get(self, digest: str) -> GraphDefinition | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT definition FROM graph_definitions WHERE hash = ?", (digest,)
            ).fetchone()
        return GraphDefinition.model_validate_json(row[0]) if row else None

    def list(self) -> builtins.list[GraphVersion]:
        """Return every stored version, the most recently seen first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT hash, first_seen_ns, last_seen_ns, "
                "json_array_length(definition, '$.nodes'), "
                "json_array_length(definition, '$.edges') "
                "FROM graph_definitions ORDER BY last_seen_ns DESC, hash"
            ).fetchall()
        return [
            GraphVersion(
                hash=digest,
                first_seen=_time(first),
                last_seen=_time(last),
                nodes=nodes,
                edges=edges,
            )
            for digest, first, last, nodes, edges in rows
        ]

    def touch(self, hashes: Iterable[str], now_ns: int) -> set[str]:
        """Mark the held hashes as seen at `now_ns` and return the others."""
        missing: set[str] = set()
        with self._lock:
            for digest in hashes:
                updated = self._conn.execute(
                    "UPDATE graph_definitions SET last_seen_ns = ? WHERE hash = ?",
                    (now_ns, digest),
                )
                if not updated.rowcount:
                    missing.add(digest)
            self._conn.commit()
        return missing
