"""The `bundle_review` family: the tools of the bundle_review node."""

import uuid
from dataclasses import dataclass
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from contextgraph import Fields
from pypsa_app.backend.agent import calls, effects, exec_tools, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.graph._reports import BundleReviewReport
from pypsa_app.backend.schemas.study import Bundle, BundleReview, Verdict
from pypsa_app.backend.services.assistant import side_branch
from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.study import edit
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.review import (
    fold_for_review,
    reviewed_hash,
    store_review,
)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="bundle_review")
# What `on_report` writes, staled on the client by the spawn tool's result.
report_touches = frozenset({"study"})


available = exec_tools.available
instructions = family.instructions(toolset, available)


@dataclass(frozen=True)
class _Material:
    """What the brief is built from, read in one transaction."""

    study_id: Any
    specs: dict[str, Any]
    bundle: dict[str, Any]
    verdict_lines: list[str]
    reviewed_hash: str


def _verdict_lines(verdict: Verdict | None) -> list[str]:
    """Every fail, warn and unchecked finding of `verdict` as '[LEVEL] code: msg'."""
    if verdict is None:
        return []
    return [
        f"[{finding.level.upper()}] {finding.code}: {finding.msg}"
        for finding in verdict.findings
        if finding.level in ("fail", "warn", "unchecked")
    ]


def _cited_ids(specs: dict[str, Any], bundle: dict[str, Any]) -> list[str]:
    """Return the topic card and every change's book/card the bundle leans on."""
    ids: list[str] = []
    topic = (specs.get("topic_card") or {}).get("value")
    if topic:
        ids.append(f"topic_card: {topic}")
    for change in Bundle.model_validate(bundle).changes:
        cited = change.justified_by
        line = f"{change.key}: {cited.book}/{cited.card}"
        if line not in ids:
            ids.append(line)
    return ids


def _read_material(db: Any, deps: TurnDeps) -> _Material | None:
    study = open_study_of(db, deps.session_id)
    if study is None or study.bundle is None:
        return None
    session = calls.session_of(db, deps)
    # Taken before the check, so a reference that changes meanwhile stales the review.
    covered = reviewed_hash(study, session.project)
    checked = edit.check_study(db, session)
    return _Material(
        study_id=study.id,
        specs=dict(study.specs or {}),
        bundle=study.bundle,
        verdict_lines=[
            *_verdict_lines(checked.specs),
            *_verdict_lines(checked.bundle),
        ],
        reviewed_hash=covered,
    )


@effects.tool(toolset, touches=frozenset())
async def read_bundle(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read what to review: specs, bundle, check verdict and cited ids."""
    deps = ctx.deps
    try:
        material = await calls.call(
            deps,
            lambda db, _access: _read_material(db, deps),
            action="review_bundle",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    if material is None:
        return {"error": "no bundle to review: write the bundle first"}
    study_id = str(material.study_id)

    def record(db: Any, _access: Any) -> None:
        def write(db: Any) -> None:
            session = chat_engine(db).open(str(deps.session_id))
            session.write(deps.step_id, "bundle_hash", material.reviewed_hash)
            session.write(deps.step_id, "study_id", study_id)

        side_branch.write_transaction(db, write)

    try:
        await calls.call(deps, record, action="review_bundle_record", write=True)
    except CallError as e:
        return await calls.error_result(deps, e)
    question = (material.specs.get("question") or {}).get("value", "")
    return {
        "question": question,
        "settled_specs": {
            key: {"value": entry.get("value"), "why": entry.get("why", "")}
            for key, entry in material.specs.items()
        },
        "bundle": material.bundle,
        "check_study_verdict": material.verdict_lines or ["no fail or warn findings"],
        "cited_ids": _cited_ids(material.specs, material.bundle),
    }


@effects.tool(toolset, touches=frozenset())
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a project-dir file."""
    return await exec_tools.read_file_impl(ctx.deps, path)


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir (git grep, ls, cat)."""
    return await exec_tools.run_shell_impl(ctx.deps, command)


@effects.tool(toolset, touches=frozenset())
async def dry_run(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Dry-run snakemake on the study's bundle, folded onto the workflow config."""
    deps = ctx.deps
    try:
        folded = await calls.call(
            deps,
            lambda db, access: fold_for_review(db, access, calls.session_of(db, deps)),
            action="review_dry_run",
            write=True,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    if folded.fails:
        return {"error": folded.fails}
    return await exec_tools.dry_run_impl(deps, folded.targets, folded.configfile)


async def on_report(
    deps: TurnDeps,
    step_id: str,
    report: Fields,
    partial: bool,  # noqa: FBT001 the hook contract
) -> None:
    """Store a complete review of the bundle `read_bundle` read, which must have run."""
    if (
        partial
        or not isinstance(report, BundleReviewReport)
        or report.outcome != "reviewed"
    ):
        return

    def store(db: Any, _access: Any) -> None:
        values = chat_engine(db).open(str(deps.session_id)).step(step_id).values
        if "bundle_hash" not in values or "study_id" not in values:
            msg = "reported reviewed without calling read_bundle"
            raise RuntimeError(msg)
        covered, study_id = str(values["bundle_hash"]), str(values["study_id"])
        review = BundleReview.model_validate(
            {
                "findings": list(report.findings),
                "dry_run_ok": bool(report.dry_run_ok),
                "dry_run_tail": report.dry_run_tail or "",
                "plain_summary": report.plain_summary or "",
            }
        )

        def write(db: Any) -> None:
            store_review(
                db,
                uuid.UUID(study_id),
                review.model_dump(mode="json"),
                covered,
            )

        side_branch.write_transaction(db, write)

    await calls.call(deps, store, action="store_review", write=True)
