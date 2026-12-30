"""The one environment filter of local subprocesses.

Runs, tool calls and environment installs execute code nobody has vetted, so
none of them may see the parent's settings or secrets.
"""

import os
from collections.abc import Mapping
from pathlib import Path

DENIED_PREFIXES = ("PYPSA_APP_", "EXEC_HOST_")
DENIED_SUFFIXES = ("_KEY", "_SECRET", "_TOKEN", "_PASSWORD")
# The app sets it for itself; user code keeps its own dotenv loading.
DENIED_NAMES = ("PYTHON_DOTENV_DISABLED",)


def subprocess_env(parent: Mapping[str, str] | None = None) -> dict[str, str]:
    """`parent` minus the `DENIED_*` prefixes, suffixes and names."""
    return {
        name: value
        for name, value in (os.environ if parent is None else parent).items()
        if not name.upper().startswith(DENIED_PREFIXES)
        and not name.upper().endswith(DENIED_SUFFIXES)
        and name.upper() not in DENIED_NAMES
    }


def ceiling_env(workdir: str) -> dict[str, str]:
    """Return what keeps git in `workdir` from finding a repository around it."""
    return {"GIT_CEILING_DIRECTORIES": str(Path(workdir).resolve().parent)}
