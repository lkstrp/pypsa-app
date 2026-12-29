"""The `study_specs` family: settle and check the study's specs."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.json_value import JsonValue
from pypsa_app.backend.services.study import edit

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="study_specs")


available: Gate = lambda _deps: True  # noqa: E731


_family_instructions = family.instructions(toolset, available)


def instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the family text, the study's path where scoping, then its specs."""
    text = _family_instructions(ctx)
    if text is None:
        return text
    on_change_path = ctx.deps.project.change_path
    if on_change_path is not None:
        path = (
            TREE.render("path-change") if on_change_path else TREE.render("path-bundle")
        )
        text = f"{text}\n\n{path}"
    specs = ctx.deps.project.specs_block
    if specs is not None:
        text = f"{text}\n\n{TREE.render('study-specs', specs=specs)}"
    return text


def _fail_lines(verdict: dict[str, Any] | None) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    if verdict is None:
        return []
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict["findings"]
        if finding["level"] == "fail"
    ]


@effects.tool(toolset, touches=frozenset({"study"}))
async def settle_spec(
    ctx: RunContext[TurnDeps], key: str, value: JsonValue, why: str
) -> dict[str, Any]:
    """Settle one specs key the turn the user confirms it.

    `value` is the agreed value in the key's own shape, `why` the one-line
    reason. A key outside the vocabulary or a value of the wrong shape is
    refused with the [FAIL] lines. Returns the stage after the write, every
    settled entry and the specs verdict at that stage: fix every [FAIL]
    finding, [WARN] findings are advisory. Settling a key again replaces it.
    """
    return await calls.result(
        ctx.deps,
        calls.call(
            ctx.deps,
            lambda db, access: edit.settle_spec(
                db, access, calls.session_of(db, ctx.deps), key, value, why
            ),
            action="settle_spec",
        ),
    )


@effects.tool(toolset, touches=frozenset({"study"}))
async def drop_spec(ctx: RunContext[TurnDeps], key: str) -> dict[str, Any]:
    """Retract a settled specs key the user takes back.

    Refused for a key that is not settled. Returns the same result as settle_spec.
    """
    return await calls.result(
        ctx.deps,
        calls.call(
            ctx.deps,
            lambda db, access: edit.drop_spec(
                db, access, calls.session_of(db, ctx.deps), key
            ),
            action="drop_spec",
        ),
    )


@effects.tool(toolset, touches=frozenset())
async def check_study(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Rerun every check on the study. Read-only.

    The checks run at the study's current stage, which the result names. It
    returns the specs verdict, the bundle verdict once a bundle is written,
    `passed`, and a `fix` list of every '[FAIL] code: msg' line in both. Work
    down that list before moving on. An unchecked finding also keeps `passed`
    false: what it names could not be read, so check again later.
    """
    try:
        checked = await calls.call(
            ctx.deps,
            lambda db, _access: edit.check_study(db, calls.session_of(db, ctx.deps)),
            action="check_study",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    body = checked.model_dump(mode="json")
    body["fix"] = [*_fail_lines(body["specs"]), *_fail_lines(body["bundle"])]
    return body
