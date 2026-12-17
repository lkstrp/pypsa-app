"""The case route: a persona's declared expectations, history and branch tree."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from console.api.branch_view import branch_view
from console.api.results_schemas import CaseTree, CaseView
from console.api.schemas import BatchBranches
from console.evals import results
from console.evals.personas import load_personas
from console.evals.records import tree_from_json, trial_row, trial_rows

_NOT_FOUND = 404

router = APIRouter()


def _tree(request: Request, key: str) -> CaseTree | None:
    store = request.app.state.batches
    latest = store.latest_trees(key)
    if latest is None:
        return None
    batch, trees = latest
    rows = {r.interview: r for r in trial_rows(store, batch)}
    return CaseTree(
        batch=batch,
        trees=[
            BatchBranches(
                case_name=key,
                trial_index=index,
                tree=branch_view(tree_from_json(raw), rows),
            )
            for index, raw in trees
        ],
    )


@router.get("/api/cases/{key}")
async def get_case(request: Request, key: str) -> CaseView:
    persona = next((p for p in load_personas() if p.key == key), None)
    records = request.app.state.batches.case_rows(key)
    if persona is None and not records:
        raise HTTPException(_NOT_FOUND, "unknown case")
    history = results.case_history([trial_row(r) for r in records])
    return CaseView(
        key=key,
        name=None if persona is None else persona.name,
        kind=None if persona is None else persona.kind,
        tier=None if persona is None else persona.tier,
        opener=None if persona is None else persona.opener,
        expect=(
            {}
            if persona is None
            else persona.expect.model_dump(exclude_none=True, exclude_defaults=True)
        ),
        must_not=[] if persona is None else persona.must_not,
        history=history,
        tree=_tree(request, key),
    )
