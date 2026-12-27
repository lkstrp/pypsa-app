"""The documents family: listing, reading and saving a project's documents."""

from typing import Any

from pydantic import ValidationError
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, charts_tools, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.agent import DocumentRefPart
from pypsa_app.backend.schemas.documents import DocumentKind, TableBody
from pypsa_app.backend.services.assistant import document_actions

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="documents")


def available(deps: TurnDeps) -> bool:
    """Show the document tools on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available)


def _dump(result: Any) -> dict[str, Any]:
    return result.model_dump(mode="json", exclude_none=True)


async def _refusal_result(deps: TurnDeps, e: CallRefusal) -> dict[str, Any]:
    """Return the error result of a refusal, listing the reports a missing one had."""
    if e.code == ErrorCode.DOCUMENT_CONFLICT:
        document = e.body["document"]
        number = document["version"]["number"]
        return {
            "error": e.detail,
            "current": {
                "address": f"{document['address']}@{number}",
                "version": number,
                "body": document["body"],
            },
        }
    candidates = e.body.get("candidates")
    if candidates is not None:
        return {"error": e.detail, "reports": candidates}
    return await calls.error_result(deps, e)


@effects.tool(toolset, touches=frozenset())
async def list_documents(
    ctx: RunContext[TurnDeps], kind: DocumentKind
) -> dict[str, Any]:
    """List the project's documents of one kind, most recently saved first.

    Each comes as address, name, version and updated_at; a report also has its
    slug and heading (the text of its first markdown heading, left out when it has
    none). An address from this list is what the other document tools take as
    `document`.
    """
    deps = ctx.deps
    try:
        listed = await calls.call(
            deps,
            lambda db, access: document_actions.list_documents_action(db, access, kind),
            action="list_documents",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    return _dump(listed)


@effects.tool(toolset, touches=frozenset())
async def read_document(
    ctx: RunContext[TurnDeps], document: str | None = None
) -> dict[str, Any]:
    """Read a document.

    Gives its `address` pinned to the version read, that `version` and its
    `body`. A save needs the version.

    `document` is an address, `<kind>:<id>`, a report also `report:<slug>` (the
    address of a stage block). `@<n>` after it reads an older version; one the
    user autosaved may be gone, dropped when they typed on. Leave it out only
    for the focused report. With none focused and none named, ask the user.
    """
    deps = ctx.deps
    try:
        read = await calls.call(
            deps,
            lambda db, access: document_actions.read_document_action(
                db, access, document, deps.focused_report_id
            ),
            action="read_document",
            write=False,
        )
    except CallRefusal as e:
        return await _refusal_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return _dump(read)


async def _drawn(
    deps: TurnDeps, document: str | None, body: dict[str, Any]
) -> dict[str, Any]:
    """Return a table body's rows or refusal; nothing for another kind."""
    if document is None or not document.startswith("table:"):
        return {}
    try:
        table = TableBody.model_validate(body)
    except ValidationError:
        return {}  # The save refuses it, naming the field.
    return await charts_tools.draw_table(deps, table.definition, action="save_document")


@effects.tool(
    toolset,
    touches=frozenset({"boards", "documents", "project-contents"}),
    part=DocumentRefPart,
)
async def save_document(
    ctx: RunContext[TurnDeps],
    version: int,
    body: dict[str, Any],
    document: str | None = None,
) -> dict[str, Any]:
    """Save a document's whole body, replacing it.

    `version` is the one `read_document` or the previous save returned, the
    version your body was made from. If a newer one exists, nothing is saved and
    the result is {"error": ..., "current": {...}}: merge your change into
    `current["body"]` and save again with `current["version"]`.

    `body` is the kind's body: `{"markdown": ...}` for a report, a map's spec for
    a map, `{"definition": ..., "caption": ...}` for a chart or a table. A body
    the kind refuses returns {"error": ...}. The result holds the address and the new
    version, not the body. A table's query runs first: a refusal saves nothing, and
    the result also has `columns`, `total_rows`, `unit`, `notes` and `sample`.

    `document` is an address without a version. Leave it out only for the focused
    report. With none focused and none named, ask the user.
    """
    deps = ctx.deps
    drawn = await _drawn(deps, document, body)
    if "error" in drawn:
        return drawn
    try:
        saved = await calls.call(
            deps,
            lambda db, access: document_actions.save_document_action(
                db,
                access,
                document,
                deps.focused_report_id,
                version=version,
                body=body,
                message_id=deps.message_id,
            ),
            action="save_document",
        )
    except CallRefusal as e:
        return await _refusal_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    result = {k: v for k, v in _dump(saved).items() if k != "body"} | drawn
    if saved.version == version:
        return {**result, "unchanged": True}
    deps.turn_changes.note_document(saved.document_id, "edited")
    return result


@effects.tool(
    toolset,
    touches=frozenset({"documents", "project-contents"}),
    part=DocumentRefPart,
)
async def create_report(ctx: RunContext[TurnDeps], name: str) -> dict[str, Any]:
    """Create an empty report named `name`.

    Create it when the user asks for a new report or agrees to one. Returns its
    address, slug and ref; fill it with `edit_report` using that slug as `report`.
    """
    deps = ctx.deps
    try:
        created = await calls.call(
            deps,
            lambda db, access: document_actions.create_report_action(
                db, access, name, deps.message_id
            ),
            action="create_report",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    deps.turn_changes.note_document(created.document_id, "created")
    return _dump(created)


@effects.tool(
    toolset,
    touches=frozenset({"documents", "project-contents"}),
    part=DocumentRefPart,
)
async def edit_report(
    ctx: RunContext[TurnDeps],
    old_string: str,
    new_string: str,
    report: str | None = None,
) -> dict[str, Any]:
    """Replace one snippet of a report with another.

    `report` is a slug: the part after `report:` of a stage block address, or
    one from `list_documents`. Leave it out only for the focused report. With
    none focused and none named, ask the user.

    Quote `old_string` exactly from `read_document`'s markdown. It needs no
    version and applies to the report as it is now, so the user's saved edits
    survive. The snippet must be unique: a missing or repeated one returns
    {"error": ...}, so add surrounding context and retry. An empty `old_string`
    fills an empty report with `new_string`.
    """
    deps = ctx.deps
    try:
        edited, changed = await calls.call(
            deps,
            lambda db, access: document_actions.edit_report_action(
                db,
                access,
                report,
                deps.focused_report_id,
                old_string,
                new_string,
                deps.message_id,
            ),
            action="edit_report",
        )
    except CallRefusal as e:
        return await _refusal_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    if not changed:
        return {**_dump(edited), "unchanged": True}
    deps.turn_changes.note_document(edited.document_id, "edited")
    return _dump(edited)
