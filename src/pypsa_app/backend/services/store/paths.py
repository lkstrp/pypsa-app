"""Sorted prefix lookups over paths, without building any path's ancestors."""

from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence

from pypsa_app.backend.schemas.limits import PATH_MAX
from runner.plugin.pypsa_app_snapshot import link_destination

# Links followed to resolve one destination.
MAX_HOPS = 40


class PathIndex:
    """A set of paths that answers which one lies above a path."""

    def __init__(self, paths: Iterable[str]) -> None:
        # Entries beneath a kept one are left out, so the entry before a path
        # is the only one that can lie above it.
        self._keys: list[str] = []
        for key in sorted(path + "/" for path in paths):
            if not self._keys or not key.startswith(self._keys[-1]):
                self._keys.append(key)

    def above(self, path: str) -> str | None:
        """Return the topmost indexed path strictly above `path`."""
        key = path + "/"
        i = bisect_left(self._keys, key)
        if i and key.startswith(self._keys[i - 1]):
            return self._keys[i - 1][:-1]
        return None


def rows_below(sorted_paths: Sequence[str], path: str) -> range:
    """Return the indexes of the `sorted_paths` strictly beneath `path`."""
    # "0" is the character after "/".
    start = bisect_left(sorted_paths, path + "/")
    return range(start, bisect_left(sorted_paths, path + "0", start))


class LinkIndex:
    """A proposal's links, followed without a path ever outgrowing `PATH_MAX`."""

    def __init__(self, targets: Mapping[str, str]) -> None:
        """Take each link path's raw target."""
        self.dests: dict[str, str | None] = {}
        for path, target in targets.items():
            dest = link_destination(path, target)
            self.dests[path] = None if dest is None else _bounded(dest)
        self._above = PathIndex(targets)

    def above(self, path: str) -> str | None:
        """Return the topmost link strictly above `path`."""
        return self._above.above(path)

    def through(self, link: str, path: str) -> str | None:
        """Return where `path`, at or beneath `link`, goes once `link` is followed.

        None when the link dangles or the result is over `PATH_MAX`.
        """
        dest = self.dests[link]
        return None if dest is None else _bounded(dest + path[len(link) :])


def _bounded(path: str) -> str | None:
    return path if len(path) <= PATH_MAX else None
