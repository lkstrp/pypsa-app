"""The landing tiles the app's frontend registry offers, read from a repo checkout.

Their seed sentences open a seeded persona's first turn.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

# One tile entry of the frontend registry: id, label, icon, then the seed
# sentence the tile puts in the composer.
_TILE_RE = re.compile(
    r'id:\s*"?([A-Za-z_-]+)"?,\s*label:\s*"([^"]+)",\s*icon:\s*\w+,\s*seed:\s*"([^"]+)"'
)
_TILES_FILE = "frontend/app/src/features/assistant/study-types.ts"


def tiles_from_repo(app_repo: Path) -> list[tuple[str, str, str]]:
    """Return the landing tiles (id, label, seed sentence) the registry lists.

    The tiles come from the frontend's registry; the playground's id is a
    constant there, read as `playground`.
    """
    path = app_repo / _TILES_FILE
    if not path.is_file():
        return []
    return [
        ("playground" if tile_id == "PLAYGROUND" else tile_id, label, seed)
        for tile_id, label, seed in _TILE_RE.findall(path.read_text())
    ]


def tile_seeds(app_repo: Path) -> dict[str, str]:
    """Tile id to the sentence it seeds, for a seeded persona's opener."""
    return {tile_id: seed for tile_id, _label, seed in tiles_from_repo(app_repo)}
