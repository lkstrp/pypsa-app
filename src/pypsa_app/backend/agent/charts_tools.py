"""The charts family: chart creation from a definition, no exec needed.

The family text names the chart kinds and the figures a board draws by itself.
What a kind accepts is not in the prompt: `chart_reference` returns it for one
kind when a definition of that kind is written or changed, so the tools take a
definition as a plain object and check it here. The provider no longer holds
the model to the definition's schema, and a definition this check refuses is a
`ModelRetry` that counts against the toolset's `max_retries`, as a schema
refusal did.
"""

import json
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import ChartPart, ChartRef, ChartRefPart
from pypsa_app.backend.schemas.boards import (
    PlaceDefinition,
    PlacedEntry,
    PlaceEntry,
    PlaceItem,
    ScopeKind,
)
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_MEMBERS,
    MAX_NETWORKS,
    ChartDefinition,
)
from pypsa_app.backend.schemas.directive import definition_payload
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.assistant import chart_readback
from pypsa_app.backend.services.charts import reference
from pypsa_app.backend.services.charts.definition import source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.inputs.describe import describe_input
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.recipes import NetworkSet, recipes
from pypsa_app.backend.services.charts.render import render_chart_written
from pypsa_app.backend.services.charts.sample import row_sample
from recordstats import METRICS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="charts", max_retries=3)


def available(deps: TurnDeps) -> bool:
    """Show the chart tools on every turn."""
    del deps
    return True


_DEFINITION: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)
_FILE_KINDS = frozenset(
    source_of(v) for v in CHART_VARIANTS if "files" in v.model_fields
)
# The kinds with a form that draws series or panels, which the limits bound.
_SERIES_KINDS = frozenset(
    source_of(v) for v in CHART_VARIANTS if any(r.facets for r in v.FORMS.values())
)
_STYLE, _PATCH = "style", "echarts"


def kinds() -> str:
    """One `- <source>: <what it draws>` line per chart kind, in order.

    The line is the first line of the variant's docstring.
    """
    return "\n".join(
        f"- {source_of(v)}: {(v.__doc__ or '').strip().splitlines()[0]}"
        for v in CHART_VARIANTS
    )


def limits() -> str:
    """Return the limits every chart keeps.

    They name `MAX_SERIES`, `MAX_PANELS`, `MAX_NETWORKS`, `MAX_MEMBERS` and the
    metrics `METRICS` marks non-additive.
    """
    intensive = ", ".join(
        sorted(name for name, spec in METRICS.items() if not spec.additive)
    )
    return (
        f"Limits: at most {MAX_SERIES} series, at most {MAX_PANELS} panels and "
        f"at most {MAX_NETWORKS} networks on one chart "
        f"({MAX_MEMBERS} members on compare); cannot be summed across "
        f"components: {intensive}."
    )


def _notes(kind: str) -> str | None:
    """Return the rules of a kind the schemas do not state, if it has any."""
    if kind == "statistics":
        return TREE.render("chart-notes-statistics")
    if kind in _FILE_KINDS:
        return TREE.render("chart-notes-files")
    if kind == _STYLE:
        return TREE.render("chart-notes-style")
    if kind == _PATCH:
        return TREE.render("chart-notes-echarts")
    return None


def _ready(kind: str) -> str | None:
    """Return the multi-network recipes of a kind, as definitions to start from."""
    placeholders = NetworkSet(("<network-1>", "<network-2>"))
    lines = []
    for r in recipes("networks"):
        built = r.build(placeholders)
        if isinstance(built, str) or built.source != kind:
            continue
        query = built.query.model_dump(mode="json", exclude_unset=True)
        compact = json.dumps(query, separators=(",", ":"))
        lines.append(
            f"- {r.slug}: {r.role}: source={built.source} form={built.form} "
            f"query={compact}"
        )
    if not lines:
        return None
    return "\n".join(["Ready definitions of this kind; add the networks:", *lines])


def reference_text(kind: str) -> str:
    """Return what one kind accepts: its section, its rules and its recipes.

    `kind` is a chart source, `style` or `echarts`. Raises `KeyError` for any
    other name.
    """
    if kind == _STYLE:
        parts = [reference.style_section(), _notes(kind)]
    elif kind == _PATCH:
        parts = [reference.patch_section(), _notes(kind)]
    else:
        parts = [reference.source_section(kind), _notes(kind), _ready(kind)]
        if kind in _SERIES_KINDS:
            parts.append(limits())
    return "\n\n".join(part for part in parts if part)


def _definition(raw: dict[str, Any], where: str = "") -> ChartDefinition:
    """Return the typed definition, else a `ModelRetry` naming what to change.

    A retry counts against the toolset's `max_retries` like a refusal of the
    parameter schema would, so a model stuck on a definition ends the turn.
    """
    names = reference.source_names()
    source = raw.get("source")
    if source not in names:
        msg = f"{where}source must be one of {', '.join(names)}; got {source!r}"
        raise ModelRetry(msg)
    try:
        return _DEFINITION.validate_python(raw)
    except ValidationError as e:
        found = []
        for error in e.errors(include_url=False, include_input=False):
            path = [str(part) for part in error["loc"] if part != source]
            found.append(f"{where}{'.'.join(path) or 'definition'}: {error['msg']}")
        hint = f'`chart_reference` with "{source}" lists what this kind takes.'
        raise ModelRetry("\n".join([*found, hint])) from e


def _items(raw: list[dict[str, Any]]) -> list[PlaceItem]:
    """Return the typed board items, else a `ModelRetry` naming the item to fix."""
    items: list[PlaceItem] = []
    for position, item in enumerate(raw):
        where = f"item {position}: "
        try:
            if "entry" in item:
                items.append(PlaceEntry.model_validate(item))
                continue
            definition = item.get("definition")
            if not isinstance(definition, dict):
                msg = f"{where}give a `definition` object or an `entry`"
                raise ModelRetry(msg)
            typed = _definition(definition, f"{where}definition.")
            items.append(PlaceDefinition.model_validate({**item, "definition": typed}))
        except ValidationError as e:
            found = where + "; ".join(
                f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"
                for error in e.errors(include_url=False, include_input=False)
            )
            raise ModelRetry(found) from e
    return items


def figures() -> str:
    """One `- <slug>: <title>. <role>` line per catalogue entry, in order."""
    return "\n".join(f"- {e.slug}: {e.title}. {e.role}" for e in recipes("network"))


instructions = family.instructions(
    toolset,
    available,
    kinds=kinds(),
    figures=figures(),
)


_FILE_HINTS = {
    "live": (
        "A run is live; wait for the run to finish, then call create_chart again."
    ),
}


def _file_state_result(refusal: CallRefusal) -> dict[str, Any]:
    """Return the result for an input file the hub cannot serve yet.

    It comes with the next step.
    """
    state = refusal.body["state"]
    path = refusal.body["path"]
    hint = _FILE_HINTS.get(state, "The file is unavailable; explain that to the user.")
    return {"error": str(refusal), "state": state, "path": path, "hint": hint}


@effects.tool(toolset, touches=frozenset(), part=ChartPart)
async def create_chart(
    ctx: RunContext[TurnDeps], definition: dict[str, Any]
) -> dict[str, Any]:
    """Validate a chart definition and draw it in the chat.

    `definition` is an object: `source` (the chart kind), `networks` (record
    paths from list_networks, in the order the chart draws them) or `files`,
    and what the kind takes beside them (`form`, `query`, `style` and so on).
    `chart_reference` lists that for a kind; a definition from
    `describe_network`, a topic card or `read_chart` is passed as it is. A
    refusal names the field or rule to change; fix the definition and call
    again. Nothing is stored: the result's `directive` is the whole chart, a
    `::chart{...}` line to paste as is into a finding or a message. To change
    the chart's content, call again; the directive's own attributes are for
    the frame (title, subtitle, caption, credit, width) and a network path
    repair. The result also carries `title` and `lint`: the encoding the chart
    resolved to (x, series, series_count, points, unit), notes about anything
    collapsed and the first rows the chart drew. Read it to check the chart
    says what you intend before you quote it. `chart_id` names this chart in
    the chat.
    """
    try:
        typed = _definition(definition)
        rendered = await calls.acall(
            ctx.deps,
            lambda db, access: render_chart_written(db, access.project, typed),
            action="create_chart",
            write=False,
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    shown = rendered.model_dump(mode="json", include={"directive", "title", "lint"})
    shown["lint"]["sample"] = row_sample(rendered.data)
    return {
        **shown,
        "chart_id": ctx.tool_call_id or uuid4().hex,
        "definition": definition_payload(rendered.definition),
        "project_id": ctx.deps.project.project_id,
    }


@effects.tool(toolset, touches=frozenset())
async def chart_reference(ctx: RunContext[TurnDeps], kind: str) -> str | dict[str, Any]:
    """Return what a chart kind accepts: its forms, its fields and its rules.

    `kind` is a chart source as the chart text lists them (`statistics`,
    `sankey` and so on), `style` for the presentation knobs every chart takes,
    or `echarts` for the option patch. Call it before writing a definition of
    that kind or changing one; once per kind in a chat is enough.
    """
    del ctx
    try:
        return reference_text(kind)
    except KeyError:
        known = ", ".join([*reference.source_names(), _STYLE, _PATCH])
        return {"error": f"no chart kind {kind!r}; the kinds are {known}"}


@effects.tool(toolset, touches=frozenset())
async def describe_file(ctx: RunContext[TurnDeps], path: str) -> dict[str, Any]:
    """Describe one NetCDF, GeoTIFF, GeoJSON or CSV project file before drawing it.

    `path` is project-relative; the suffix picks the kind. A NetCDF file lists
    its variables (dims, shape, long_name, units), coordinate ranges and
    attributes; a GeoTIFF (`raster` kind) its bands, dtype, crs, width, height,
    pixel_size, bounds, bbox in lon/lat, nodata and, for an integer raster, its
    most frequent values with counts (`values`, `values_truncated`); a GeoJSON
    file its geometry types, feature count, property names, bbox and crs; a CSV
    file its columns with dtypes, row count and five sample rows. Call it
    before `create_chart` on a file, to read the names a query must use. A file
    the hub does not hold yet returns its `state` and a hint for the next step.
    """
    try:
        described = await calls.acall(
            ctx.deps,
            lambda db, access: describe_input(db, access.project, path),
            action="describe_file",
            write=False,
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return described.model_dump(mode="json")


@effects.tool(toolset, touches=frozenset({"boards", "documents"}), part=ChartRefPart)
async def place_charts(
    ctx: RunContext[TurnDeps],
    items: list[dict[str, Any]],
    network: str | None = None,
    compare: str | None = None,
    inputs: str | None = None,
) -> dict[str, Any]:
    """Put figures on a board, where the user finds them again.

    The board is a network's Results board, a run folder's Inputs board or a
    run's Compare board.

    Give exactly one target. `network` is the record path from list_networks.
    `inputs` is a run folder, as list_networks and get_run_status name it under
    `run_folder`: its Inputs board fills itself with the model's input figures over the
    folder's files, and takes further file-bound definitions only (as
    create_chart returns for a file). A network's Results board refuses them.
    `compare` is a run's uuid: its Compare board takes compare-source
    definitions only. Its entries are the `entry_id`s `get_run_status` lists
    under `compare`.
    Each item is an object, a definition or an entry. A definition item carries
    a `definition` (as for create_chart), an optional `caption`, and an optional
    `replace`: the entry id of a figure on the board to swap this one in for
    (on a network a catalogue slug or a uuid from describe_network; on a run
    folder the `entry_id` of a figure on its Inputs board). An entry item is
    `{"entry": <catalogue slug or entry id>}` and points at a figure already on
    the board: nothing is rendered or added, it answers `existing` true, and a
    hidden catalogue figure is shown again. A slug the catalogue does not draw
    for the network is refused with the reason, an unknown id is not found.
    A run's file may still be remote or arriving; the figure shows its state
    until the file lands. Placing a definition already on the board is a no-op
    that returns the existing entry with `existing` true. The batch is all or
    none: a refusal names the item to fix and nothing is placed. Each placed
    entry carries its `address`, which show_on_stage takes written as
    `<surface>#<section>/<item>`, and shows in chat as a card opening it on the
    board.
    """

    def place(
        db: "Session", access: "Access"
    ) -> tuple[ScopeKind, str, list[PlacedEntry]]:
        kind: ScopeKind
        match (network, compare, inputs):
            case (str(), None, None):
                kind, scope_id = "results", network
            case (None, str(), None):
                kind, scope_id = "compare", str(calls.uuid_arg(compare, "compare"))
            case (None, None, str()):
                kind, scope_id = "inputs", PurePosixPath(inputs).as_posix()
            case _:
                msg = "give exactly one of network, compare and inputs"
                raise UnprocessableError(msg)
        placed = boards.place_charts(
            db, access, kind, scope_id, typed, ctx.deps.message_id
        )
        return kind, scope_id, placed

    try:
        typed = _items(items)
        kind, scope_id, placed = await calls.call(
            ctx.deps, place, action="place_charts", write=True
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    for p in placed:
        if p.document_id is not None and p.document is not None:
            ctx.deps.turn_changes.note_document(p.document_id, p.document)
    project_id = ctx.deps.project.project_id
    return {
        "placed": [
            {
                "project_id": project_id,
                "address": boards.address_of(kind, scope_id, p.entry_id).model_dump(
                    mode="json", exclude_none=True
                ),
                **p.model_dump(mode="json"),
            }
            for p in placed
        ]
    }


@effects.tool(toolset, touches=frozenset())
async def read_chart(ctx: RunContext[TurnDeps], ref: ChartRef) -> dict[str, Any]:
    """Read back the definition of a chart already drawn.

    Use it to change one thing and keep the rest.

    `ref` names the chart by its surface. `{"surface": "chat", "chart": <chart_id>}`
    is a chart of this chat, by the `chart_id` its create_chart result carried.
    `{"surface": "board", "board": <results|inputs|compare>, "scope":
    <network path, run folder or run uuid>, "entry": <slug or entry id>}` is a
    figure on a board. `{"surface": "report", "report": <slug>, "chart": <n>}`
    is the n-th `::chart` line of a report, counted from 1 in document order,
    rows included. The result is the `definition`, its `frame`
    (title, caption and so on) and the `directive` line. A report chart also
    returns its stored `line`, to use as `old_string` in `edit_report`, and
    `version`. To modify, send the whole definition again: create_chart for a
    chat chart, `place_charts` with `replace` for a board entry, `edit_report`
    for a report line. Check the returned title matches the chart you mean.
    """
    deps = ctx.deps
    try:
        return await calls.call(
            deps,
            lambda db, access: chart_readback.read_chart_action(
                db, access, deps.session_id, deps.focused_report_id, ref
            ),
            action="read_chart",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
