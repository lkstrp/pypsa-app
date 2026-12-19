"""A run's console: every read and write goes through this package.

``append``, ``reset`` and ``delete`` write the local ``stdout.log``. ``read``,
``tail`` and ``lines`` read it while it exists, then the archived blob out of the
content store's cache, never copying it back into ``runs_path``. ``drain`` pulls
the compute backend's tail, and the ``console_*`` generators serve the log route.
"""

from __future__ import annotations

from pypsa_app.backend.services.runs.console._archive import archive
from pypsa_app.backend.services.runs.console._drain import (
    TAIL_LIMIT,
    ConsoleTail,
    drain,
)
from pypsa_app.backend.services.runs.console._files import (
    cursor,
    delete,
    reset,
    size,
)
from pypsa_app.backend.services.runs.console._files import (
    log_path as local_path,
)
from pypsa_app.backend.services.runs.console._reads import Reader, read, tail
from pypsa_app.backend.services.runs.console._state import append, state
from pypsa_app.backend.services.runs.console._stream import (
    LineTagger,
    console_json,
    console_json_bytes,
    console_sse,
    console_text,
    lines,
    sse_frame,
)

__all__ = [
    "TAIL_LIMIT",
    "ConsoleTail",
    "LineTagger",
    "Reader",
    "append",
    "archive",
    "console_json",
    "console_json_bytes",
    "console_sse",
    "console_text",
    "cursor",
    "delete",
    "drain",
    "lines",
    "local_path",
    "read",
    "reset",
    "size",
    "sse_frame",
    "state",
    "tail",
]
