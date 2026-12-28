"""The one environment filter of local subprocesses.

Runs, tool calls and environment installs execute code nobody has vetted, so
none of them may see the parent's settings or secrets.
"""

import os
from collections.abc import Mapping

DENIED_PREFIXES = ("PYPSA_APP_", "EXEC_HOST_")
DENIED_SUFFIXES = ("_KEY", "_SECRET", "_TOKEN", "_PASSWORD")


def subprocess_env(parent: Mapping[str, str] | None = None) -> dict[str, str]:
    """`parent` minus `DENIED_PREFIXES` matches and `DENIED_SUFFIXES` endings."""
    return {
        name: value
        for name, value in (os.environ if parent is None else parent).items()
        if not name.upper().startswith(DENIED_PREFIXES)
        and not name.upper().endswith(DENIED_SUFFIXES)
    }
