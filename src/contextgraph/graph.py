"""Loading a folder of node files as one validated `Graph`."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from types import MappingProxyType
from typing import TYPE_CHECKING

from pydantic import ValidationError

from contextgraph.checks import Collected, run_checks
from contextgraph.errors import GraphError, Rule, Violation
from contextgraph.nodes import Node

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from types import ModuleType

    from contextgraph.nodes import Next, NodeKind, Spawn


class Graph:
    """A loaded graph that passed every boot check. An unknown id raises `KeyError`."""

    __slots__ = ("_digest", "_entries", "_nodes", "_prose")

    def __init__(self, collected: Collected) -> None:
        nodes = {node.id: (stem, node) for stem, node in collected.nodes}
        self._nodes = MappingProxyType(nodes)
        self._prose = MappingProxyType(
            {
                node_id: collected.markdown[stem]
                for node_id, (stem, _) in nodes.items()
                if stem in collected.markdown
            }
        )
        self._entries = tuple(node.id for _, node in collected.nodes if node.entry)
        self._digest = collected.digest

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(self._nodes)

    @property
    def digest(self) -> str:
        """Identify the source files, so an edited condition body counts as new."""
        return self._digest

    @property
    def entries(self) -> tuple[str, ...]:
        return self._entries

    def node(self, node_id: str) -> Node:
        return self._nodes[node_id][1]

    def kind(self, node_id: str) -> NodeKind:
        return self.node(node_id).kind

    def next_edges(self, node_id: str) -> tuple[Next, ...]:
        return self.node(node_id).next

    def spawn_edges(self, node_id: str) -> tuple[Spawn, ...]:
        return self.node(node_id).spawn

    def prose(self, node_id: str) -> str | None:
        """Return the node's markdown, None for a job node."""
        self.node(node_id)
        return self._prose.get(node_id)


def _one_line(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or exc.title}: {err['msg']}"
            for err in exc.errors()
        )
    return f"{type(exc).__name__}: {' '.join(str(exc).split())}"


def _import_module(
    folder_key: str, path: Path
) -> tuple[ModuleType | None, Violation | None]:
    name = f"_contextgraph_{folder_key}_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        violation = Violation(
            rule=Rule.NODE_FILE, node=path.stem, detail="not importable"
        )
        return None, violation
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - a broken file becomes a violation
        del sys.modules[name]
        violation = Violation(
            rule=Rule.NODE_FILE,
            node=path.stem,
            detail=f"import failed: {_one_line(exc)}",
        )
        return None, violation
    return module, None


def _import_node(folder_key: str, path: Path) -> Node | Violation:
    module, violation = _import_module(folder_key, path)
    if violation is not None or module is None:
        return violation or Violation(
            rule=Rule.NODE_FILE, node=path.stem, detail="not importable"
        )
    node = getattr(module, "node", None)
    if node is None:
        detail = "defines no module-level `node`"
    elif not isinstance(node, Node):
        detail = f"`node` is a {type(node).__name__}, not a Node"
    else:
        return node
    return Violation(rule=Rule.NODE_FILE, node=path.stem, detail=detail)


def _import_helpers(
    folder_key: str, files: list[Path]
) -> tuple[dict[str, ModuleType], list[Violation]]:
    helpers: dict[str, ModuleType] = {}
    broken: list[Violation] = []
    for path in files:
        if not path.stem.startswith("_"):
            continue
        module, violation = _import_module(folder_key, path)
        if violation is not None:
            broken.append(violation)
        elif module is not None:
            helpers[path.stem] = module
    return helpers, broken


def _digest(folder: Path) -> str:
    """Hash names and bytes, never the folder path, so it holds across installs."""
    digest = hashlib.sha256()
    for path in sorted(
        (*folder.glob("*.py"), *folder.glob("*.md")), key=lambda p: p.name
    ):
        # the length prefixes keep bytes from moving between names and contents
        for part in (path.name.encode(), path.read_bytes()):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def collect(folder: Path) -> Collected:
    """Import the helpers and node files in `folder`, and read its markdown.

    A `_*.py` file is a helper: it imports first and is importable by its bare stem
    while the node files import. Nothing recurses.

    Raises `GraphError` when a node file fails to import or defines no `node`.
    """
    folder_key = hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:12]
    nodes: list[tuple[str, Node]] = []
    files = sorted(folder.glob("*.py"))
    helpers, broken = _import_helpers(folder_key, files)
    saved = {stem: sys.modules.get(stem) for stem in helpers}
    sys.modules.update(helpers)
    try:
        for path in files:
            if path.stem.startswith("_"):
                continue
            found = _import_node(folder_key, path)
            if isinstance(found, Violation):
                broken.append(found)
            else:
                nodes.append((path.stem, found))
    finally:
        for stem, previous in saved.items():
            if previous is None:
                sys.modules.pop(stem, None)
            else:
                sys.modules[stem] = previous
    if broken:
        raise GraphError(tuple(broken))
    markdown: Mapping[str, str] = {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted(folder.glob("*.md"))
    }
    return Collected(
        nodes=tuple(nodes),
        markdown=MappingProxyType(dict(markdown)),
        digest=_digest(folder),
    )


def load_graph(folder: Path) -> Graph:
    """Return the graph in `folder`, or a `GraphError` naming every broken rule."""
    collected = collect(folder)
    violations = run_checks(collected)
    if violations:
        raise GraphError(violations)
    return Graph(collected)
