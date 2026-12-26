"""Fill and match card path templates and build their charts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from knowledge import InputFile
    from pypsa_app.backend.schemas.catalogue import SkipReason
    from pypsa_app.backend.schemas.charts import ChartDefinition

__all__ = [
    "PLACEHOLDER",
    "Folders",
    "Resolved",
    "build_definition",
    "fill",
    "fill_all",
    "input_paths",
    "path_values",
]

PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def path_values(template: str, path: str) -> dict[str, str] | None:
    """Return the placeholder values under which `template` names `path`.

    `{run}` may span folders, any other placeholder stays within one.
    """
    pattern = ""
    last = 0
    seen: set[str] = set()
    for match in PLACEHOLDER.finditer(template):
        name = match[1]
        pattern += re.escape(template[last : match.start()])
        if name in seen:
            pattern += f"(?P={name})"
        else:
            pattern += f"(?P<{name}>{'.+' if name == 'run' else '[^/]+'})"
            seen.add(name)
        last = match.end()
    pattern += re.escape(template[last:])
    found = re.fullmatch(pattern, path)
    return None if found is None else found.groupdict()


def fill(text: str, values: dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), text)


def fill_all(node: Any, values: dict[str, str]) -> Any:
    if isinstance(node, str):
        return fill(node, values)
    if isinstance(node, list):
        return [fill_all(item, values) for item in node]
    if isinstance(node, dict):
        return {key: fill_all(item, values) for key, item in node.items()}
    return node


def input_paths(file: InputFile) -> list[str]:
    """Every path a row reads, placeholders kept."""
    paths = [file.path]
    window = file.query.get("window")
    if isinstance(window, dict) and isinstance(window.get("file"), str):
        paths.append(window["file"])
    join = file.query.get("join")
    if isinstance(join, dict) and isinstance(join.get("file"), str):
        paths.append(join["file"])
    return paths


class Folders:
    """The file names of project folders, each folder listed once."""

    def __init__(self, list_files: Callable[[str], list[str]]) -> None:
        self._list_files = list_files
        self._names: dict[str, list[str]] = {}

    def names(self, folder: str) -> list[str]:
        if folder not in self._names:
            self._names[folder] = sorted(self._list_files(folder))
        return self._names[folder]

    def has(self, path: str) -> bool:
        posix = PurePosixPath(path)
        return posix.name in self.names(posix.parent.as_posix())

    def matches(self, path: str) -> list[dict[str, str]]:
        """Return the placeholder values of every file fitting `path`, in name order."""
        posix = PurePosixPath(path)
        found = (
            path_values(posix.name, name)
            for name in self.names(posix.parent.as_posix())
        )
        return [values for values in found if values is not None]

    def first(self, path: str) -> dict[str, str] | None:
        """Return the placeholders of the first file fitting `path`, else `None`."""
        found = self.matches(path)
        return found[0] if found else None


@dataclass(frozen=True)
class Resolved:
    values: dict[str, str]
    path: str
    present: bool


def build_definition(
    folders: Folders, file: InputFile, found: Resolved
) -> ChartDefinition | SkipReason:
    # Deferred, the source registry reaches the chart profile, which imports us.
    from pypsa_app.backend.services.charts.definition import (  # noqa: PLC0415
        parse_definition,
    )

    paths = [fill(p, found.values) for p in input_paths(file)]
    if any(PLACEHOLDER.search(p) or not folders.has(p) for p in paths):
        return "NO_FILE"
    query = fill_all(file.query, found.values)
    join = query.get("join")
    raw: dict[str, Any] = {
        "source": file.source,
        "files": [found.path, *([join["file"]] if isinstance(join, dict) else [])],
        "query": query,
    }
    if file.form is not None:
        raw["form"] = file.form
    return parse_definition(raw)
