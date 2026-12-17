"""Join a persona's branch tree to the rows of its leaves."""

from __future__ import annotations

from console.api.schemas import BranchView
from console.evals.branching import BranchNode  # noqa: TC001
from console.evals.records import TrialRow  # noqa: TC001


def branch_view(node: BranchNode, rows: dict[str, TrialRow]) -> BranchView:
    row = rows.get(node.name) if node.name else None
    return BranchView(
        point=node.point,
        answer=node.answer,
        state=node.state,
        name=node.name,
        reason=node.reason,
        status=row.status if row else None,
        passed=row.passed if row else None,
        error=row.error if row else None,
        session_id=row.session_id if row else None,
        children=[branch_view(child, rows) for child in node.children],
    )
