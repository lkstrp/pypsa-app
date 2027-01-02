"""A job loads PyPSA and `datarecord` only if it reads or converts a network.

Each module set is checked in a new process, which also sees lazy imports.
"""

import os
import subprocess
import sys

import pytest

from pypsa_app.worker.jobs import CHILD_KINDS

NETWORK_STACK = ("pypsa", "datarecord")


def _assert_not_loaded(load: str, forbidden: tuple[str, ...]) -> None:
    code = (
        f"import sys\n"
        f"{load}\n"
        f"bad = [m for m in {forbidden!r} if m in sys.modules]\n"
        f"sys.exit(','.join(bad) if bad else 0)\n"
    )
    # Some hosts find numpy's C++ runtime through LD_LIBRARY_PATH only.
    keys = ("PATH", "HOME", "LD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.parametrize("kind", sorted(CHILD_KINDS))
def test_job_child_does_not_load_the_network_stack(kind: str) -> None:
    _assert_not_loaded(
        f"from pypsa_app.worker.child import child_entry\nchild_entry({kind!r})",
        NETWORK_STACK,
    )


def test_manifest_module_loads_no_network_library() -> None:
    _assert_not_loaded(
        "import pypsa_app.backend.workdir.manifest",
        (*NETWORK_STACK, "pandas", "h5py", "netCDF4", "duckdb"),
    )
