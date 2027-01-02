"""A run's console: every read and write goes through this package.

Three tiers hold the log. The local ``stdout.log`` is written by ``append`` and
removed by ``reset`` (which also drops the segment rows) and ``delete``. Once it
reaches ``runs.log_max_bytes`` it is ``capped`` and takes no more output.
``flush_segment`` cuts its unsegmented tail into bucket segments while the run is
live. ``archive`` compacts the segments and the drained remainder into one blob.
``read``, ``tail``, ``page`` and ``job_log`` use the local file while it exists, then
the archived blob out of the content store's cache, then the stitched segments,
never copying anything back into ``runs_path``. ``drain`` pulls the compute backend's
tail, and the ``console_*`` functions serve the log route.
"""

from __future__ import annotations

from pypsa_app.backend.services.runs.console._archive import archive
from pypsa_app.backend.services.runs.console._drain import (
    TAIL_LIMIT,
    Batch,
    ConsoleTail,
    drain,
)
from pypsa_app.backend.services.runs.console._files import (
    capped,
    delete,
    resume,
    size,
)
from pypsa_app.backend.services.runs.console._files import (
    log_path as local_path,
)
from pypsa_app.backend.services.runs.console._lines import LineSplitter, LineTagger
from pypsa_app.backend.services.runs.console._reads import Reader, read, tail
from pypsa_app.backend.services.runs.console._segments import flush_segment, reset
from pypsa_app.backend.services.runs.console._state import append, state
from pypsa_app.backend.services.runs.console._stream import (
    PAGE_BYTES,
    PAGE_LINES,
    console_json_bytes,
    console_sse,
    console_text,
    job_log,
    page,
    sse_frame,
)

__all__ = [
    "PAGE_BYTES",
    "PAGE_LINES",
    "TAIL_LIMIT",
    "Batch",
    "ConsoleTail",
    "LineSplitter",
    "LineTagger",
    "Reader",
    "append",
    "archive",
    "capped",
    "console_json_bytes",
    "console_sse",
    "console_text",
    "delete",
    "drain",
    "flush_segment",
    "job_log",
    "local_path",
    "page",
    "read",
    "reset",
    "resume",
    "size",
    "sse_frame",
    "state",
    "tail",
]
