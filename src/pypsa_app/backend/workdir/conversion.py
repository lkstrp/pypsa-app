"""Converting a network file into a record, in a child process.

The file is untrusted, so the child has limits and none of the app's secrets.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.process.command import physical_memory, run_watched
from pypsa_app.backend.settings.layers import current
from pypsa_app.backend.utils.text import cut
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    RESULT_FILE,
    TRANSIENT_DETAIL,
    ConversionRequest,
    ConversionResult,
    ConversionStamp,
    read_stamp,
)
from pypsa_app.backend.workdir.verified import FileChangedError, open_verified
from recordstats import private_dir
from runner.contentstore import stream_digest

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)

CHILD_COMMAND: tuple[str, ...] = (
    sys.executable,
    "-P",
    "-m",
    "pypsa_app.backend.workdir.conversion_child",
)

# No proxy variables, as they can hold a password.
CHILD_ENV: tuple[str, ...] = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "LD_LIBRARY_PATH",
    "MPLCONFIGDIR",
)

CONVERSION_TIMEOUT = 1800.0

_DEFAULT_MEMORY_MB = 8192
_DETAIL_LIMIT = 500
# Somebody stopped the conversion, so the file is not at fault.
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

# Two conversions of one source can overlap in one process, on the local thread pool.
_publish_lock = threading.Lock()


def conversion_memory_limit() -> int:
    """Return the bytes of memory one conversion may use."""
    mb = current().networks.conversion_memory_mb
    if mb is not None:
        return mb << 20
    return min(_DEFAULT_MEMORY_MB << 20, physical_memory() // 2)


def _identity(
    source: Path, display_name: str, sha256: str | None
) -> tuple[os.stat_result, str]:
    """Return the stat and sha256 of `source`, hashed unless `sha256` is given."""
    try:
        with open_verified(source) as stream:
            # With the hash the record stays current when a link of another mtime
            # replaces it.
            return os.fstat(stream.fileno()), sha256 or stream_digest(stream)
    except FileChangedError as exc:
        msg = f"{display_name} could not be read"
        raise UnprocessableError(msg) from exc


def convert_to_record(  # noqa: PLR0913
    source: Path,
    dest: Path,
    *,
    staging_root: Path,
    origin: Literal["converted", "upload"],
    source_path: str | None,
    run_id: uuid.UUID | None,
    display_name: str,
    replace: bool,
    currency: str | None,
    source_sha256: str | None = None,
    command: Sequence[str] = CHILD_COMMAND,
) -> ConversionStamp:
    """Convert the network file `source` into a stamped record at `dest`.

    `staging_root` must share a filesystem with `dest`. An existing `dest` is a
    `FileExistsError` unless `replace`. An `OSError` or a child somebody stopped is
    an `UnavailableError`. A source that cannot be loaded, or that takes more memory
    or time than a conversion may, is an `UnprocessableError`.
    """
    # Resolving here would follow a link swapped in after the check.
    source = source.absolute()
    stat, source_sha256 = _identity(source, display_name, source_sha256)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name="",
        origin=origin,
        source_path=source_path,
        source_size=stat.st_size,
        source_mtime_ns=stat.st_mtime_ns,
        source_sha256=source_sha256,
        run_id=str(run_id) if run_id else None,
        currency=currency,
    )
    token = uuid.uuid4().hex
    staged = staging_root.absolute() / token
    aside = staging_root / f"{token}.old"
    scratch: Path | None = None
    try:
        staging_root.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix="convert-", dir=private_dir()))
        request = ConversionRequest(
            source=source,
            display_name=display_name,
            staged=staged,
            scratch=scratch.absolute(),
            stamp=stamp,
        )
        written = _write_in_child(command, request)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with _publish_lock:
            if dest.exists():
                if not replace:
                    raise FileExistsError(dest)  # noqa: TRY301  # passed through below
                # Another process may have moved `dest` away already.
                with contextlib.suppress(FileNotFoundError):
                    dest.rename(aside)
            try:
                staged.rename(dest)
            except OSError:
                if dest.exists():
                    if not replace:
                        # The caller picked a free name that was taken meanwhile.
                        raise FileExistsError(dest) from None
                    # Another process published in between, and its record stands.
                    return written
                if aside.exists():
                    aside.rename(dest)
                raise
    except FileExistsError:
        raise
    except OSError as exc:
        raise UnavailableError(TRANSIENT_DETAIL) from exc
    finally:
        for leftover in (staged, aside, scratch):
            if leftover is not None:
                shutil.rmtree(leftover, ignore_errors=True)
    return written


def _write_in_child(
    command: Sequence[str], request: ConversionRequest
) -> ConversionStamp:
    """Let a child write the staged record and return the stamp it wrote."""
    limit = conversion_memory_limit()
    line = json.dumps(request.model_dump(mode="json")) + "\n"
    ended = run_watched(
        command,
        cwd=request.scratch,
        timeout=CONVERSION_TIMEOUT,
        memory_limit=limit,
        inherit=CHILD_ENV,
        stdin=line.encode(),
    )
    name = request.display_name
    result = _read_result(request.scratch)
    if ended.stopped is None and result is not None and result.status == "ok":
        written = read_stamp(request.staged)
        if written and written.model_copy(update={"name": ""}) == request.stamp:
            return written
    logger.warning(
        "Conversion of %s failed: exit code %s, stopped for %s, peak memory %s, "
        "stderr: %s",
        name,
        ended.returncode,
        ended.stopped,
        ended.peak_rss,
        ended.stderr,
    )
    if ended.stopped == "memory":
        msg = (
            f"{name} needs more than the {limit / 2**30:.3g} GB of memory a "
            "conversion may use. The file is too large, not damaged."
        )
        raise UnprocessableError(msg)
    if ended.stopped == "timeout":
        minutes = f"{CONVERSION_TIMEOUT / 60:g} minutes"
        msg = f"{name} took longer than {minutes} to convert."
        raise UnprocessableError(msg)
    if -ended.returncode in _STOP_SIGNALS:
        msg = f"the conversion of {name} was stopped"
        raise UnavailableError(msg)
    if result is not None and result.status == "refused":
        raise UnprocessableError(cut(result.detail, _DETAIL_LIMIT))
    if result is not None and result.status == "unavailable":
        raise UnavailableError(cut(result.detail, _DETAIL_LIMIT))
    msg = (
        f"the conversion of {name} stopped unexpectedly, the file may be damaged "
        "or need more memory than was free"
    )
    raise UnprocessableError(msg)


def _read_result(scratch: Path) -> ConversionResult | None:
    """Return what the child answered, `None` without a valid answer."""
    try:
        return ConversionResult.model_validate_json(
            (scratch / RESULT_FILE).read_bytes()
        )
    except (OSError, ValueError):
        return None
