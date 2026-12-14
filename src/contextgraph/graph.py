"""Loading a folder of node files into one validated `Graph`."""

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
    from pathlib import Path

    from contextgraph.nodes import Next, NodeKind, Spawn


class Graph:
    """A loaded graph that passed every boot check. An unknown id raises `KeyError`."""

    __slots__ = ("_entries", "_nodes", "_prose")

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

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(self._nodes)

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
        """The node's markdown, None for a job node."""
        self.node(node_id)
        return self._prose.get(node_id)


def _one_line(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or exc.title}: {err['msg']}"
            for err in exc.errors()
        )
    return f"{type(exc).__name__}: {' '.join(str(exc).split())}"


def _import_node(folder_key: str, path: Path) -> Node | Violation:
    name = f"_contextgraph_{folder_key}_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return Violation(rule=Rule.NODE_FILE, node=path.stem, detail="not importable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - a broken node file becomes a violation
        del sys.modules[name]
        return Violation(
            rule=Rule.NODE_FILE,
            node=path.stem,
            detail=f"import failed: {_one_line(exc)}",
        )
    node = getattr(module, "node", None)
    if node is None:
        detail = "defines no module-level `node`"
    elif not isinstance(node, Node):
        detail = f"`node` is a {type(node).__name__}, not a Node"
    else:
        return node
    return Violation(rule=Rule.NODE_FILE, node=path.stem, detail=detail)


def collect(folder: Path) -> Collected:
    """Import every node file in `folder` and read its markdown, without recursing.

    Raises `GraphError` when a node file fails to import or defines no `node`,
    or a markdown file is unreadable.
    """
    folder_key = hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:12]
    nodes: list[tuple[str, Node]] = []
    broken: list[Violation] = []
    for path in sorted(folder.glob("*.py")):
        if path.name == "__init__.py":
            continue
        found = _import_node(folder_key, path)
        if isinstance(found, Violation):
            broken.append(found)
        else:
            nodes.append((path.stem, found))
    markdown: dict[str, str] = {}
    for path in sorted(folder.glob("*.md")):
        try:
            markdown[path.stem] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            broken.append(
                Violation(
                    rule=Rule.NODE_FILE,
                    node=path.stem,
                    detail=f"unreadable markdown: {_one_line(exc)}",
                )
            )
    if broken:
        raise GraphError(tuple(broken))
    return Collected(nodes=tuple(nodes), markdown=MappingProxyType(markdown))


def load_graph(folder: Path) -> Graph:
    """The graph in `folder`, or a `GraphError` naming every broken rule.

    Node files are imported, so their code runs before any check: load only
    folders trusted as application code.
    """
    collected = collect(folder)
    violations = run_checks(collected)
    if violations:
        raise GraphError(violations)
    return Graph(collected)
