"""The boot checks a collected graph runs before it becomes a `Graph`."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from contextgraph.errors import Rule, Violation
from contextgraph.nodes import NodeKind

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from contextgraph.nodes import Node


@dataclass(frozen=True)
class Collected:
    """Each node the loader found with its file stem, and the markdown by stem."""

    nodes: tuple[tuple[str, Node], ...]
    markdown: Mapping[str, str]

    @property
    def by_id(self) -> dict[str, Node]:
        """Each node by id, the first file winning a duplicate."""
        found: dict[str, Node] = {}
        for _, node in self.nodes:
            found.setdefault(node.id, node)
        return found


def _ids_and_targets(collected: Collected) -> list[Violation]:
    counts = Counter(node.id for _, node in collected.nodes)
    violations = [
        Violation(
            rule=Rule.UNIQUE_IDS,
            node=node_id,
            detail=f"{count} node files define this id",
        )
        for node_id, count in sorted(counts.items())
        if count > 1
    ]
    for _, node in collected.nodes:
        for kind, edges in (("next", node.next), ("spawn", node.spawn)):
            violations.extend(
                Violation(
                    rule=Rule.EDGE_TARGET,
                    node=node.id,
                    detail=f"{kind} edge to unknown node {edge.target!r}",
                )
                for edge in edges
                if edge.target not in counts
            )
    return violations


def _reach(
    by_id: Mapping[str, Node], starts: Iterable[str], *, spawn: bool
) -> list[str]:
    """Return the nodes reachable from `starts` through `next` (and `spawn`) edges.

    The nodes are in order. The starts are included, and edges to unknown targets are
    skipped.
    """
    seen: dict[str, None] = {}
    queue = [s for s in starts if s in by_id]
    while queue:
        node_id = queue.pop(0)
        if node_id in seen:
            continue
        seen[node_id] = None
        node = by_id[node_id]
        targets = [e.target for e in node.next]
        if spawn:
            targets += [e.target for e in node.spawn]
        queue.extend(t for t in targets if t in by_id)
    return list(seen)


def _entry(collected: Collected) -> list[Violation]:
    if any(node.entry for _, node in collected.nodes):
        return []
    return [
        Violation(rule=Rule.ENTRY, node="<graph>", detail="no node carries `entry`")
    ]


def _main_branch(collected: Collected) -> list[Violation]:
    """Main-branch nodes are interactive and declare `next`.

    That is a declared way out, not an available one. A step whose `next`
    conditions are all false stays where it is.
    """
    by_id = collected.by_id
    entries = [node.id for _, node in collected.nodes if node.entry]
    violations = []
    for node_id in _reach(by_id, entries, spawn=False):
        node = by_id[node_id]
        if node.kind is not NodeKind.INTERACTIVE:
            detail = f"a {node.kind} node on the main branch, which is interactive only"
        elif not node.next:
            detail = "on the main branch without a `next` edge, which never ends"
        else:
            continue
        violations.append(Violation(rule=Rule.MAIN_BRANCH, node=node_id, detail=detail))
    return violations


def _spawned_by(by_id: Mapping[str, Node]) -> dict[str, list[str]]:
    spawners: dict[str, list[str]] = {}
    for node_id, node in by_id.items():
        for edge in node.spawn:
            if edge.target in by_id:
                spawners.setdefault(edge.target, []).append(node_id)
    return spawners


def _reaches_report(collected: Collected) -> list[Violation]:
    by_id = collected.by_id
    return [
        Violation(
            rule=Rule.REACHES_REPORT,
            node=target,
            detail=f"spawned by {', '.join(sources)}, but no node it reaches "
            "through `next` may report",
        )
        for target, sources in _spawned_by(by_id).items()
        if not any(
            by_id[n].report is not None for n in _reach(by_id, [target], spawn=False)
        )
    ]


def _blocking_spawn(collected: Collected) -> list[Violation]:
    by_id = collected.by_id
    violations = []
    for node_id, node in by_id.items():
        for edge in node.spawn:
            if edge.blocking or edge.target not in by_id:
                continue
            interactive = [
                n
                for n in _reach(by_id, [edge.target], spawn=True)
                if by_id[n].kind is NodeKind.INTERACTIVE
            ]
            if interactive:
                violations.append(
                    Violation(
                        rule=Rule.BLOCKING_SPAWN,
                        node=node_id,
                        detail=f"non-blocking spawn of {edge.target!r} reaches "
                        f"interactive node {interactive[0]!r}",
                    )
                )
    return violations


def _scope_keys(collected: Collected) -> list[Violation]:
    written = {key for _, node in collected.nodes for key in node.writes} | {
        key
        for _, node in collected.nodes
        for edge in node.spawn
        for key in edge.into.values()
    }
    return [
        Violation(
            rule=Rule.SCOPE_KEY,
            node=node.id,
            detail=f"reads {key!r}, which no node writes",
        )
        for _, node in collected.nodes
        for key in node.reads
        if key not in written
    ]


def _report_mapping(collected: Collected) -> list[Violation]:
    by_id = collected.by_id
    violations: list[Violation] = []
    for node_id, node in by_id.items():
        for edge in node.spawn:
            if not edge.into or edge.target not in by_id:
                continue
            reported: set[str] = set()
            for reached in _reach(by_id, [edge.target], spawn=False):
                model = by_id[reached].report
                if model is not None:
                    reported.update(model.model_fields)
            violations.extend(
                Violation(
                    rule=Rule.REPORT_MAPPING,
                    node=node_id,
                    detail=f"maps field {field!r}, which no report reachable "
                    f"from {edge.target!r} through `next` has",
                )
                for field in edge.into
                if field not in reported
            )
    return violations


def _prose_files(collected: Collected) -> list[Violation]:
    violations = []
    for stem, node in collected.nodes:
        has_prose = stem in collected.markdown
        if node.kind is NodeKind.JOB and has_prose:
            detail = f"a job node, which has no prose, beside {stem}.md"
        elif node.kind is not NodeKind.JOB and not has_prose:
            detail = f"a {node.kind} node without its prose file {stem}.md"
        else:
            continue
        violations.append(Violation(rule=Rule.PROSE_FILE, node=node.id, detail=detail))
    stems = {stem for stem, _ in collected.nodes}
    violations.extend(
        Violation(
            rule=Rule.PROSE_FILE,
            node=md_stem,
            detail=f"{md_stem}.md has no node file {md_stem}.py",
        )
        for md_stem in collected.markdown
        if md_stem not in stems
    )
    return violations


_CHECKS: tuple[Callable[[Collected], list[Violation]], ...] = (
    _ids_and_targets,
    _entry,
    _main_branch,
    _reaches_report,
    _blocking_spawn,
    _scope_keys,
    _report_mapping,
    _prose_files,
)


def run_checks(collected: Collected) -> tuple[Violation, ...]:
    """Every violation of every check, empty when the graph is valid."""
    return tuple(v for check in _CHECKS for v in check(collected))
