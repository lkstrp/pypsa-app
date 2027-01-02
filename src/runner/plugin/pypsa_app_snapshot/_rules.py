"""Which paths a snapshot leaves out and which materialise copies rather than links."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from posixpath import basename, dirname, isabs, join, normpath
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

_HASH = re.compile(r"[0-9a-f]{64}")
_SNAKEMAKE = (
    "conda",
    "conda-archive",
    "storage",
    "locks",
    "shadow",
    "iocache",
    "source_cache",
    "auxiliary",
    "singularity",
)
EXCLUDED = (
    ".git",
    ".pixi",
    ".pypsa-app/state",
    ".pypsa-app/runs",
    *(f".snakemake/{name}" for name in _SNAKEMAKE),
)

# The store's limits on a row, `PathText` and `LinkTarget` of its publish body.
MAX_PATH_CHARS = 512
MAX_LINK_CHARS = 1024

# 2000-01-01T00:00:00Z, the mtime of a blob downloaded into the tier.
OLD_MTIME_NS = 946684800 * 10**9


def is_excluded(path: str) -> bool:
    """Whether the workdir-relative `path` is an excluded path or lies under one.

    A `.git` counts at any depth, and case is ignored as some file systems do.
    """
    folded = path.casefold()
    return ".git" in folded.split("/") or any(
        folded == ex or folded.startswith(f"{ex}/") for ex in EXCLUDED
    )


def holds_excluded(path: str) -> bool:
    """Say whether an excluded path lies below the directory `path`.

    That is the case for `.pypsa-app`, which holds the walk state. A nested `.git`
    does not count.
    """
    return any(ex.startswith(f"{path.casefold()}/") for ex in EXCLUDED)


def matches_any(path: str, patterns: Sequence[str]) -> bool:
    """Whether a pattern matches ``path`` or one of its leading directories."""
    parts = path.split("/")
    return any(
        fnmatchcase("/".join(parts[:i]), pattern)
        for pattern in patterns
        for i in range(1, len(parts) + 1)
    )


# The config and record the app writes into a run's folder, and the folders above.
_RUN_FILE = re.compile(
    r"runs(/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}(/(config|record)\.yaml)?)?"
)


def left_out(path: str, patterns: Sequence[str]) -> bool:
    """Whether an exclude pattern keeps `path` from travelling.

    None does so for the app's own run files, which a run reads its config from, or
    for a folder that leads to them.
    """
    return matches_any(path, patterns) and not _RUN_FILE.fullmatch(path)


def is_hash(value: object) -> bool:
    """Whether `value` is a sha256 in lowercase hex, the only form of a blob's name."""
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def is_copied(path: str, tracked: set[str]) -> bool:
    """Whether materialise writes `path` as a copy instead of a link into the tier."""
    return (
        path.startswith((".snakemake/", ".pypsa-app/"))
        or basename(path) == ".snakemake_timestamp"
        or path in tracked
    )


def climbs_after_name(target: str) -> bool:
    """Say whether `target` has a `..` after a named segment.

    The kernel resolves it against wherever that segment's link points rather than
    lexically.
    """
    named = False
    for part in target.split("/"):
        if part == "..":
            if named:
                return True
        elif part not in ("", "."):
            named = True
    return False


def link_inside(path: str, target: str) -> bool:
    """Whether the link at `path` names a relative target inside the workdir.

    An excluded path such as `.git` does not count as inside.
    """
    if not target or isabs(target) or "\0" in target or climbs_after_name(target):
        return False
    resolved = normpath(join(dirname(path), target))
    return (
        resolved != ".."
        and not resolved.startswith("../")
        and not is_excluded(resolved)
    )


def beneath_link(path: str, links: Collection[str]) -> bool:
    """Whether a folder on the way to `path` is itself one of `links`."""
    parts = path.split("/")
    return any("/".join(parts[:i]) in links for i in range(1, len(parts)))


def link_destination(path: str, target: str) -> str | None:
    """Return the project path the link `path` resolves to.

    The result is None when `target` is not a relative text, climbs after a named
    segment, leaves the project, names the root or lies on an excluded path.
    """
    if not target or target.startswith("/") or "\\" in target or "\0" in target:
        return None
    if climbs_after_name(target):
        return None
    resolved = normpath(join(dirname(path), target))
    if resolved in (".", "..") or resolved.startswith(("../", "/")):
        return None
    return None if is_excluded(resolved) else resolved


def fits_store(text: str, limit: int) -> bool:
    """Whether the store's publish body can hold `text` in a field of `limit`."""
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return len(text) <= limit


def path_problem(
    path: str, *, stored: bool = True
) -> Literal["invalid", "excluded"] | None:
    """Why the store refuses the snapshot path `path`, None when it accepts it.

    Without `stored` the store's limits on the text do not count.
    """
    if (
        not path
        or (stored and not fits_store(path, MAX_PATH_CHARS))
        or path.startswith("/")
        or "\\" in path
        or normpath(path) != path
        or {".", ".."} & set(path.split("/"))
    ):
        return "invalid"
    if is_excluded(path) or holds_excluded(path):
        return "excluded"
    return None
