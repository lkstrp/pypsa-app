"""The process that loads one network file and writes its record.

It has none of the app's settings, so it imports neither them nor the database.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import traceback
from pathlib import Path

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.workdir.manifest import (
    RESULT_FILE,
    TRANSIENT_DETAIL,
    ConversionRequest,
    ConversionResult,
    network_name,
)
from pypsa_app.backend.workdir.record import (
    load_source_network,
    write_network_record,
)
from recordstats import set_record_pin_dir


def _end_with_parent() -> None:
    """End the process once stdin closes, which it does when the parent dies."""
    # Not `sys.stdin`, whose lock a blocked thread would hold at shutdown.
    while os.read(0, 4096):
        pass
    os._exit(1)


def _convert(request: ConversionRequest, spill: Path) -> None:
    n = load_source_network(request.source, display_name=request.display_name)
    name = network_name(n.name) or Path(request.display_name).stem
    stamp = request.stamp.model_copy(update={"name": name})
    write_network_record(n, request.staged, stamp=stamp, spill=spill)


def main() -> None:
    """Convert what the request on stdin names and answer in the scratch."""
    request = ConversionRequest.model_validate(json.loads(sys.stdin.buffer.readline()))
    threading.Thread(target=_end_with_parent, daemon=True).start()
    # The parent removes the scratch, and so a killed child's copy of the source.
    set_record_pin_dir(lambda: request.scratch / "pins")
    spill = request.scratch / "spill"
    try:
        _convert(request, spill)
        result = ConversionResult(status="ok")
    except UnprocessableError as exc:
        traceback.print_exc()
        result = ConversionResult(status="refused", detail=exc.detail)
    except UnavailableError as exc:
        traceback.print_exc()
        result = ConversionResult(status="unavailable", detail=exc.detail)
    except OSError:
        traceback.print_exc()
        result = ConversionResult(status="unavailable", detail=TRANSIENT_DETAIL)
    if result.status != "ok":
        # On a full disk the answer needs the room these hold.
        for leftover in (request.staged, spill):
            shutil.rmtree(leftover, ignore_errors=True)
    (request.scratch / RESULT_FILE).write_text(result.model_dump_json())


if __name__ == "__main__":
    main()
