"""Git config and environment for every git call that touches a workdir.

A workdir's git config, and that of any repository nested in it, must never run
code on the host.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

GIT_HARDENING: tuple[tuple[str, str], ...] = (
    ("core.fsmonitor", "false"),
    ("core.hooksPath", "/dev/null"),
    # Empty resets the helper list, so a 401 fails instead of hanging in a helper.
    ("credential.helper", ""),
    ("safe.bareRepository", "explicit"),
    ("submodule.recurse", "false"),
    ("fetch.recurseSubmodules", "false"),
)

# The inherited variables a host git call keeps, never server secrets.
GIT_ENV_NAMES: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "LD_LIBRARY_PATH",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_NOSYSTEM",
)


def hardened_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy `env` with the hardening appended after its own `GIT_CONFIG_*` entries.

    The caller's entries survive and the hardening, coming last, wins.
    """
    out = dict(env or {})
    count = int(out.get("GIT_CONFIG_COUNT", "0"))
    for offset, (key, value) in enumerate(GIT_HARDENING):
        out[f"GIT_CONFIG_KEY_{count + offset}"] = key
        out[f"GIT_CONFIG_VALUE_{count + offset}"] = value
    out["GIT_CONFIG_COUNT"] = str(count + len(GIT_HARDENING))
    return out


def git_env() -> dict[str, str]:
    """Return the allowlisted part of `os.environ` plus the hardening.

    A missing object stays missing. Fetching it from a remote the workdir's config
    names could run that config's `core.sshCommand`.
    """
    kept = {name: os.environ[name] for name in GIT_ENV_NAMES if name in os.environ}
    return hardened_env({**kept, "GIT_NO_LAZY_FETCH": "1"})
