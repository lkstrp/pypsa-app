"""The one owner of snakemake CLI semantics.

Parse, merge and render the sticky last-flag-wins flag family, refuse the denied
flags everywhere and the app-owned reserved flags at the client boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "DENIED_FLAGS",
    "RESERVED_FLAGS",
    "STICKY_FLAGS",
    "DeniedFlagError",
    "ReservedFlagError",
    "SnakemakeArgs",
    "SnakemakeArgsError",
    "merge",
    "names_snakefile",
    "parse",
    "parse_client_args",
    "render",
    "targets",
]

# Each of these is argparse nargs="+" parsed into a dict. Snakemake 9.27
# replaces the whole family on a later occurrence, so `render` emits one merged
# flag per family.
STICKY_FLAGS: tuple[str, ...] = (
    "--set-resources",
    "--set-threads",
    "--set-scatter",
    "--set-resource-scopes",
    "--config",
)
# Destructive or state-faking, refused by `parse` and so everywhere.
DENIED_FLAGS: tuple[str, ...] = (
    "--delete-all-output",
    "--delete-temp-output",
    "--unlock",
    "--cleanup-metadata",
    "--cleanup-shadow",
    "--touch",
    "--dry-run",
    "--directory",
)
# Composed by the app or the backend, refused only in client args.
_OWNERS = {
    "--profile": "set by the compute backend",
    "--workflow-profile": "set by the compute backend",
    "--executor": "set by the compute backend",
    "--configfile": "set by the run request",
    "--logger": "owned by the runner",
}
RESERVED_FLAGS: tuple[str, ...] = tuple(_OWNERS)

# Spelling -> canonical flag, measured against snakemake 9.27's argparse.
_ALIASES = {
    "-C": "--config",
    "--dryrun": "--dry-run",
    "-n": "--dry-run",
    "-t": "--touch",
    "-d": "--directory",
    "--cm": "--cleanup-metadata",
    "-e": "--executor",
    "--configfiles": "--configfile",
}
_SPELLINGS = {
    **{f: f for f in (*STICKY_FLAGS, *DENIED_FLAGS, *RESERVED_FLAGS)},
    **_ALIASES,
}
_LONG_SPELLINGS = tuple(s for s in _SPELLINGS if s.startswith("--"))
# Snakemake's zero-argument short options, which argparse lets a cluster chain.
_SHORT_SWITCHES = frozenset("hntkfFlSDvpa")
# The long ones a run that builds targets may carry, in full spelling.
_LONG_SWITCHES = frozenset(
    {
        "--all-temp",
        "--allow-ambiguity",
        "--benchmark-extended",
        "--conda-not-block-search-path-envvars",
        "--debug",
        "--debug-dag",
        "--drop-metadata",
        "--force",
        "--force-use-threads",
        "--forceall",
        "--ignore-incomplete",
        "--ii",
        "--immediate-submit",
        "--is",
        "--job-deploy-sources",
        "--keep-going",
        "--keep-incomplete",
        "--keep-storage-local-copies",
        "--no-hooks",
        "--no-temp",
        "--nocolor",
        "--nolock",
        "--not-retrieve-storage",
        "--notemp",
        "--nt",
        "--printshellcmds",
        "--replace-workflow-config",
        "--rerun-incomplete",
        "--ri",
        "--show-failed-logs",
        "--skip-script-cleanup",
        "--trust-io-cache",
        "--use-apptainer",
        "--use-conda",
        "--use-envmodules",
        "--use-singularity",
        "--verbose",
    }
)


class SnakemakeArgsError(ValueError):
    """A snakemake argument list this module refuses; `flag` names the culprit."""

    def __init__(self, flag: str, message: str) -> None:
        super().__init__(message)
        self.flag = flag


def _shown(flag: str, token: str | None) -> str:
    return flag if token in (None, flag) else f"{token} (resolves to {flag})"


class DeniedFlagError(SnakemakeArgsError):
    """A denied flag appeared before `--`."""

    def __init__(self, flag: str, token: str | None = None) -> None:
        super().__init__(flag, f"snakemake flag {_shown(flag, token)} is not allowed")


class ReservedFlagError(SnakemakeArgsError):
    """A reserved flag appeared before `--` in client args, `owner` says who sets it."""

    def __init__(self, flag: str, token: str | None = None) -> None:
        self.owner = _OWNERS[flag]
        super().__init__(flag, f"snakemake flag {_shown(flag, token)} is {self.owner}")


@dataclass(frozen=True)
class SnakemakeArgs:
    """Sticky families as `flag -> key -> value`.

    Also the opaque tail in order, and whatever followed `--`.
    """

    sticky: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    tail: tuple[str, ...] = ()
    positionals: tuple[str, ...] = ()


def _resolve(token: str) -> tuple[str, ...]:
    """Return the canonical flags `token` may name.

    An exact spelling wins over abbreviation, so `--config` never reads as
    `--configfile`. A short cluster stops at its first value-taking character.
    """
    if token.startswith("--"):
        head = token.split("=", 1)[0]
        if head == "--":
            return ()
        if head in _SPELLINGS:
            return (_SPELLINGS[head],)
        return tuple(
            dict.fromkeys(_SPELLINGS[s] for s in _LONG_SPELLINGS if s.startswith(head))
        )
    if not token.startswith("-"):
        return ()
    switches, rest = _cluster(token)
    return tuple(
        _ALIASES[f"-{char}"] for char in switches + rest[:1] if f"-{char}" in _ALIASES
    )


def _cluster(token: str) -> tuple[str, str]:
    """Split a single-dash `token` into its leading zero-argument switches and the rest.

    The rest opens at the first value-taking character.
    """
    body = token[1:]
    end = next(
        (i for i, char in enumerate(body) if char not in _SHORT_SWITCHES), len(body)
    )
    return body[:end], body[end:]


def _listed(token: str, tier: Sequence[str]) -> str | None:
    """Return the first flag of `tier` that `token` may name."""
    named = _resolve(token)
    return next((flag for flag in tier if flag in named), None)


def _sticky(arg: str) -> tuple[str, str | None, str | None] | None:
    """Return `(flag, inline_value, switches)` when `arg` opens a sticky family.

    A long arg counts when it names exactly one flag, abbreviations included,
    as snakemake's argparse reads them. An ambiguous prefix stays opaque. A
    short flag may close a cluster such as `-pC`, whose leading switches come
    back as one `-p` token for the tail.
    """
    if arg.startswith("--"):
        named = _resolve(arg)
        if len(named) != 1 or named[0] not in STICKY_FLAGS:
            return None
        _, sep, inline = arg.partition("=")
        return named[0], inline if sep else None, None
    if not arg.startswith("-"):
        return None
    switches, rest = _cluster(arg)
    flag = _ALIASES.get(f"-{rest[:1]}", "")
    if flag not in STICKY_FLAGS:
        return None
    # `-C=v` and argparse's attached short form `-Ck=v` are `--config`.
    value = rest[1:]
    attached = value[1:] if value.startswith("=") else value or None
    return flag, attached, f"-{switches}" if switches else None


def names_snakefile(args: Sequence[str] | None) -> bool:
    """Whether the argv fragment points snakemake at a Snakefile of its own."""
    for arg in args or ():
        if arg == "--":
            return False
        if arg.startswith("--"):
            head = arg.split("=", 1)[0]
            # Shorter prefixes are ambiguous to snakemake's argparse.
            if len(head) > len("--s") and "--snakefile".startswith(head):
                return True
        elif arg.startswith("-") and _cluster(arg)[1].startswith("s"):
            return True
    return False


def _split(flag: str, value: str) -> tuple[str, str]:
    key, sep, val = value.partition("=")
    if not sep:
        raise SnakemakeArgsError(flag, f"{flag} value {value!r} is not key=value")
    return key, val


def parse(args: Sequence[str] | None) -> SnakemakeArgs:
    """Split an argv fragment into sticky families, opaque tail and positionals."""
    tokens = list(args or ())
    sticky: dict[str, dict[str, str]] = {}
    tail: list[str] = []
    positionals: tuple[str, ...] = ()
    i = 0
    while i < len(tokens):
        arg = tokens[i]
        i += 1
        if arg == "--":
            positionals = tuple(tokens[i:])
            break
        denied = _listed(arg, DENIED_FLAGS)
        if denied:
            raise DeniedFlagError(denied, arg)
        hit = _sticky(arg)
        if hit is None:
            tail.append(arg)
            continue
        flag, inline, switches = hit
        if switches:
            tail.append(switches)
        if inline is not None:
            values = [inline]
        else:
            values = []
            while i < len(tokens) and not tokens[i].startswith("-"):
                values.append(tokens[i])
                i += 1
        if not values:
            raise SnakemakeArgsError(flag, f"{flag} needs at least one key=value")
        family = sticky.setdefault(flag, {})
        for value in values:
            key, val = _split(flag, value)
            family[key] = val
    return SnakemakeArgs(sticky=sticky, tail=tuple(tail), positionals=positionals)


def parse_client_args(args: Sequence[str] | None) -> SnakemakeArgs:
    """Parse args a client (a run request or the assistant) passed.

    Also refuses the reserved flags the app or backend composes itself.
    """
    parsed = parse(args)
    for arg in args or ():
        if arg == "--":
            break
        reserved = _listed(arg, RESERVED_FLAGS)
        if reserved:
            raise ReservedFlagError(reserved, arg)
    return parsed


def targets(args: Sequence[str]) -> list[str]:
    """Return the targets `args` name for certain.

    Those are the bare words at the start, after a zero-argument switch and after
    `--`. One after any other flag may be that flag's value, so it is left out.
    """
    found: list[str] = []
    bare = True
    for i, arg in enumerate(args):
        if arg == "--":
            return [*found, *args[i + 1 :]]
        if arg.startswith("--"):
            bare = arg in _LONG_SWITCHES
        elif arg.startswith("-"):
            bare = not _cluster(arg)[1]
        elif bare:
            found.append(arg)
    return found


def merge(*layers: SnakemakeArgs) -> SnakemakeArgs:
    """Fold layers, least specific first.

    Later keys replace earlier ones, tails and positionals concatenate.
    """
    sticky: dict[str, dict[str, str]] = {}
    tail: list[str] = []
    positionals: list[str] = []
    for layer in layers:
        for flag, family in layer.sticky.items():
            sticky.setdefault(flag, {}).update(family)
        tail.extend(layer.tail)
        positionals.extend(layer.positionals)
    return SnakemakeArgs(
        sticky=sticky, tail=tuple(tail), positionals=tuple(positionals)
    )


def render(args: SnakemakeArgs) -> list[str]:
    """Emit the tail, then one flag per non-empty family, then `--` positionals.

    Families follow the tail so an nargs="+" flag never swallows a bare target.
    """
    out = list(args.tail)
    for flag in STICKY_FLAGS:
        family = args.sticky.get(flag)
        if family:
            out.append(flag)
            out.extend(f"{k}={v}" for k, v in family.items())
    if args.positionals:
        out.extend(("--", *args.positionals))
    return out
