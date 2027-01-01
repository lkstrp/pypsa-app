"""Stand-ins for the conversion child, run as scripts through `stub_child`."""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path


def stub_child(behaviour: str) -> tuple[str, ...]:
    """Return the `command` of a conversion child that does `behaviour`."""
    return (sys.executable, "-P", __file__, behaviour)


def _answer(status: str, detail: str = "") -> None:
    Path("result.json").write_text(json.dumps({"status": status, "detail": detail}))


def _half_record(request: dict) -> None:
    staged = Path(request["staged"])
    staged.mkdir()
    (staged / "half.parquet").write_bytes(b"PAR1")


def main(behaviour: str) -> None:
    request = json.loads(sys.stdin.buffer.readline())
    # Tells the test where the child ran, beside the staging root.
    Path(request["staged"]).parents[1].joinpath("child-cwd").write_text(str(Path.cwd()))
    if behaviour == "killed_halfway":
        _half_record(request)
        os.kill(os.getpid(), signal.SIGKILL)
    elif behaviour == "terminated":
        os.kill(os.getpid(), signal.SIGTERM)
    elif behaviour in ("list_env", "list_env_after_import"):
        if behaviour == "list_env_after_import":
            # What the real child runs, which imports pypsa.
            from pypsa_app.backend.workdir import conversion_child  # noqa: F401
        _answer("refused", ",".join(sorted(os.environ)))
    elif behaviour == "unavailable":
        _half_record(request)
        _answer("unavailable", "the record could not be written")
    elif behaviour == "hold_memory":
        # Written bytes, not zeroed pages, so that they are resident.
        held = b"x" * (300 << 20)
        time.sleep(30)
        del held
    elif behaviour == "ok_with_another_stamp":
        _half_record(request)
        stamp = request["stamp"] | {"name": "n", "source_sha256": "0" * 64}
        manifest = {"meta": {"pypsa_app": stamp}}
        Path(request["staged"], "manifest.json").write_text(json.dumps(manifest))
        _answer("ok")


if __name__ == "__main__":
    main(sys.argv[1])
