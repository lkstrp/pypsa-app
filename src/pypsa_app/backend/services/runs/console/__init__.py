"""A run's console: every read and write goes through this package.

Three tiers hold the log. The local ``stdout.log`` is written by ``append`` and
removed by ``reset`` (which also drops the segment rows) and ``delete``.
``flush_segment`` cuts its unsegmented tail into bucket segments while the run is
live. ``archive`` compacts the segments and the drained remainder into one blob.
``read``, ``tail`` and ``lines`` use the local file while it exists, then the
archived blob out of the content store's cache, then the stitched segments, never
copying anything back into ``runs_path``. ``drain`` pulls the compute backend's
tail, and the ``console_*`` generators serve the log route.
"""

from __future__ import annotations

from pypsa_app.backend.services.runs.console._archive import archive
from pypsa_app.backend.services.runs.console._drain import (
    TAIL_LIMIT,
    ConsoleTail,
    drain,
)
from pypsa_app.backend.services.runs.console._files import (
    delete,
    resume,
    size,
)
from pypsa_app.backend.services.runs.console._files import (
    log_path as local_path,
)
from pypsa_app.backend.services.runs.console._reads import Reader, read, tail
from pypsa_app.backend.services.runs.console._segments import flush_segment, reset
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
    "delete",
    "drain",
    "flush_segment",
    "lines",
    "local_path",
    "read",
    "reset",
    "resume",
    "size",
    "sse_frame",
    "state",
    "tail",
]
