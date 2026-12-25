"""Git command prefixes for the calls handed to a `Transport`."""

from __future__ import annotations

import shlex

from runner.plugin.pypsa_app_snapshot import (
    GIT_ENV_NAMES,
    GIT_HARDENING,
    hardened_env,
)

__all__ = [
    "GIT_ENV_NAMES",
    "GIT_HARDENING",
    "hardened_env",
    "hardened_prefix",
    "isolated_prefix",
]


def hardened_prefix() -> str:
    """Return the hardening as a shell-quoted `KEY=VALUE` prefix.

    The prefix is for a command string.
    """
    env = hardened_env()
    count = env.pop("GIT_CONFIG_COUNT")
    pairs = [("GIT_CONFIG_COUNT", count), *env.items()]
    return " ".join(f"{name}={shlex.quote(value)}" for name, value in pairs)


def isolated_prefix() -> str:
    """Return an `env -i` prefix passing the allowlist and the hardening."""
    # `+` keeps an unset name unset instead of empty.
    keep = " ".join(f'${{{name}+"{name}=${name}"}}' for name in GIT_ENV_NAMES)
    return f"env -i {keep} {hardened_prefix()}"
