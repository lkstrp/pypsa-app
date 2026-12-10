"""migrate map board entries to map documents

Data-only revision for the retired ``map`` board scope. Each project's map-scope
board entries become one map document named "Map", then the entries are deleted.
Stored agent ``chart-ref`` parts naming the map scope become text parts, so a
session still loads. Raw SQL and JSON only: no app models or services.

Revision ID: 0091
Revises: 0090
Create Date: 2026-12-08 20:30:00.000000

"""

import logging
import uuid
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0091"
down_revision: str | Sequence[str] | None = "0090"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

# chart source -> (layer type, source kind, definition key holding the path list)
_LAYER_TYPES = {
    "grid": ("grid", "file", "files"),
    "geometry": ("geometry", "file", "files"),
    "capacity_map": ("capacity_map", "network", "networks"),
}
_PARAM_KEYS = ("form", "query", "style", "echarts")

_board_entries = sa.table(
    "board_entries",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("scope_kind", sa.String()),
    sa.column("position", sa.Integer()),
    sa.column("title", sa.Text()),
    sa.column("definition", sa.JSON()),
    sa.column("created_at", sa.TIMESTAMP()),
)
_map_documents = sa.table(
    "map_documents",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("spec", sa.JSON()),
)
_agent_messages = sa.table(
    "agent_messages",
    sa.column("id", sa.Uuid()),
    sa.column("parts", sa.JSON()),
)


def _layer(entry_id: Any, title: str | None, definition: Any) -> dict[str, Any] | None:
    """The map layer for one stored chart definition, or None when it has no
    valid layer form (a source kind maps do not draw, or a path outside the project).
    """
    if not isinstance(definition, dict):
        return None
    source = definition.get("source")
    spec = _LAYER_TYPES.get(source) if isinstance(source, str) else None
    if spec is None:
        logger.warning("map entry %s skipped: source %r", entry_id, source)
        return None
    layer_type, source_kind, key = spec
    paths = definition.get(key)
    path = paths[0] if isinstance(paths, list) and paths else None
    if not isinstance(path, str) or not path:
        logger.warning("map entry %s skipped: no %s", entry_id, key)
        return None
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts:
        logger.warning(
            "map entry %s skipped: path %r is not project-relative", entry_id, path
        )
        return None
    layer: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "type": layer_type,
        "name": title or None,
        "source": {"kind": source_kind, "path": path, "hash": None},
        "params": {k: definition[k] for k in _PARAM_KEYS if k in definition},
        "visible": True,
        "opacity": None,
    }
    visible = definition.get("visible")
    if isinstance(visible, bool):
        layer["visible"] = visible
    opacity = definition.get("opacity")
    if isinstance(opacity, int | float) and not isinstance(opacity, bool):
        if 0 <= opacity <= 1:
            layer["opacity"] = opacity
    return layer


def _migrate_entries(bind: sa.engine.Connection) -> None:
    rows = bind.execute(
        sa.select(
            _board_entries.c.id,
            _board_entries.c.project_id,
            _board_entries.c.title,
            _board_entries.c.definition,
        )
        .where(_board_entries.c.scope_kind == "map")
        .order_by(
            _board_entries.c.project_id,
            _board_entries.c.position,
            _board_entries.c.created_at,
        )
    ).all()
    layers: dict[Any, list[dict[str, Any]]] = {}
    for entry_id, project_id, title, definition in rows:
        project_layers = layers.setdefault(project_id, [])
        layer = _layer(entry_id, title, definition)
        if layer is not None:
            project_layers.append(layer)
    for project_id, project_layers in layers.items():
        spec = {"version": 1, "camera": None, "basemap": None, "layers": project_layers}
        bind.execute(
            sa.insert(_map_documents).values(
                id=uuid.uuid4(), project_id=project_id, name="Map", spec=spec
            )
        )
    bind.execute(sa.delete(_board_entries).where(_board_entries.c.scope_kind == "map"))


def _migrate_messages(bind: sa.engine.Connection) -> None:
    """Replace a map-scope chart-ref part with a text part naming the figure."""
    for message_id, parts in bind.execute(
        sa.select(_agent_messages.c.id, _agent_messages.c.parts)
    ).all():
        items = parts.get("parts") if isinstance(parts, dict) else None
        if not isinstance(items, list):
            continue
        changed = False
        out = []
        for part in items:
            if (
                isinstance(part, dict)
                and part.get("type") == "chart-ref"
                and part.get("scope_kind") == "map"
            ):
                title = part.get("title") or "A figure"
                part = {
                    "type": "text",
                    "text": f"{title} (placed on the retired project map)",
                }
                changed = True
            out.append(part)
        if changed:
            bind.execute(
                sa.update(_agent_messages)
                .where(_agent_messages.c.id == message_id)
                .values(parts={**parts, "parts": out})
            )


def upgrade() -> None:
    """Upgrade data."""
    bind = op.get_bind()
    _migrate_entries(bind)
    _migrate_messages(bind)


def downgrade() -> None:
    """Irreversible: the map board entries and chart-ref parts are gone."""
    msg = "0091 is a data migration and cannot be reversed"
    raise NotImplementedError(msg)
