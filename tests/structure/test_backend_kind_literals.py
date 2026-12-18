"""No app module outside the kind registry branches on a backend kind's name."""

from __future__ import annotations

import ast
import itertools

from tests.structure.walker import SRC_ROOT, parse, py_files

APP = SRC_ROOT / "pypsa_app"
KINDS_DIR = APP / "backend" / "services" / "runs" / "compute" / "kinds"
KIND_LITERALS = frozenset({"local", "slurm-ssh"})


def _is_kind_literal(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value in KIND_LITERALS


def _is_kind_ref(node: ast.expr) -> bool:
    """A `.type` attribute, a bare name `kind` (or `*_kind`), or its `.name`."""
    if isinstance(node, ast.Attribute):
        return node.attr == "type" or (node.attr == "name" and _is_kind_ref(node.value))
    if isinstance(node, ast.Name):
        return node.id == "kind" or node.id.endswith("_kind")
    return False


def _compares_kind(left: ast.expr, right: ast.expr) -> bool:
    return (_is_kind_literal(left) and _is_kind_ref(right)) or (
        _is_kind_literal(right) and _is_kind_ref(left)
    )


def _in_collection(node: ast.Compare) -> bool:
    """`x.type in ("local", "slurm-ssh")`."""
    return _is_kind_ref(node.left) and any(
        isinstance(operand, ast.Tuple | ast.List | ast.Set)
        and any(_is_kind_literal(e) for e in operand.elts)
        for operand in node.comparators
    )


def _compare_hits(node: ast.Compare) -> bool:
    operands = [node.left, *node.comparators]
    return _in_collection(node) or any(
        _compares_kind(a, b) for a, b in itertools.pairwise(operands)
    )


def _literal_comparisons(tree: ast.Module) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and _compare_hits(node):
            lines.append(node.lineno)
        elif isinstance(node, ast.Match) and _is_kind_ref(node.subject):
            lines.extend(
                case.pattern.lineno
                for case in node.cases
                if any(
                    isinstance(p, ast.MatchValue) and _is_kind_literal(p.value)
                    for p in ast.walk(case.pattern)
                )
            )
    return sorted(lines)


def test_no_module_compares_a_kind_against_a_literal_name() -> None:
    offenders = [
        f"{path.relative_to(APP)}:{line}"
        for path in py_files(APP)
        if KINDS_DIR not in path.parents
        for line in _literal_comparisons(parse(path))
    ]
    assert offenders == [], "ask the kind registry instead of comparing names"


def test_the_check_sees_a_literal_comparison() -> None:
    tree = ast.parse(
        "if row.type == 'local': ...\n"
        "match kind:\n    case 'slurm-ssh': ...\n"
        "if mode == 'local': ...\n"
        "if kind.name == 'slurm-ssh': ...\n"
        "if spec.name == 'local': ...\n"
    )
    assert _literal_comparisons(tree) == [1, 3, 5]
