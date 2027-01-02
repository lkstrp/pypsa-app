"""The charts family: chart creation from a definition, no exec needed.

The family text names the chart kinds and the figures a board draws by itself.
What a kind accepts is not in the prompt: `chart_reference` returns it for one
kind when a definition of that kind is written or changed, so the tools take a
definition as a plain object and check it here. The provider no longer holds
the model to the definition's schema, and a definition this check refuses is a
`ModelRetry` that counts against the toolset's `max_retries`, as a schema
refusal did. `create_table` types its definition: a table has two small shapes.
"""

import json
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field, TypeAdapter, ValidationError
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.output import capped, cut
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import ErrorCode, UnprocessableError
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import ChartPart, ChartRefPart, TablePart
from pypsa_app.backend.schemas.boards import (
    MAX_PLACED,
    PlaceAddress,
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
    ChartRenderResponse,
)
from pypsa_app.backend.schemas.directive import cite_directive, definition_payload
from pypsa_app.backend.schemas.documents import ChartBody, TableBody
from pypsa_app.backend.schemas.limits import Note
from pypsa_app.backend.schemas.tables import TableDefinition
from pypsa_app.backend.services import boards, pointers
from pypsa_app.backend.services.assistant import chart_readback
from pypsa_app.backend.services.charts import reference
from pypsa_app.backend.services.charts.definition import source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.inputs.describe import describe_input
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.recipes import NetworkSet, recipes
from pypsa_app.backend.services.charts.render import render_chart_written
from pypsa_app.backend.services.charts.sample import CELL_CHARS, row_sample
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents.kinds import NAME_MAX
from pypsa_app.backend.services.tables.render import render_table_request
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


def _scope(text: str) -> Address | None:
    """Return the place `text` names, None for every place."""
    if text == "everywhere":
        return None
    try:
        return Address.parse(text)
    except UnprocessableError as e:
        msg = f'scope is "everywhere" or a place address, got {text!r}'
        raise UnprocessableError(msg) from e


def _items(raw: list[dict[str, Any]]) -> list[PlaceItem]:
    """Return the typed board items, else a `ModelRetry` naming the item to fix."""
    items: list[PlaceItem] = []
    for position, item in enumerate(raw):
        where = f"item {position}: "
        try:
            if "entry" in item:
                items.append(PlaceEntry.model_validate(item))
                continue
            if "address" in item:
                items.append(PlaceAddress.model_validate(item))
                continue
            definition = item.get("definition")
            if not isinstance(definition, dict):
                msg = f"{where}give a `definition` object, an `entry` or an `address`"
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
    "live": ("A run is live; wait for the run to finish, then call the tool again."),
}


def _file_state_result(refusal: CallRefusal) -> dict[str, Any]:
    """Return the result for an input file the hub cannot serve yet."""
    if refusal.code == ErrorCode.NETWORK_CONVERTING:
        return {"error": str(refusal)}
    state = refusal.body["state"]
    path = refusal.body["path"]
    hint = _FILE_HINTS.get(state, "The file is unavailable; explain that to the user.")
    return {"error": str(refusal), "state": state, "path": path, "hint": hint}


SERIES_NAME_CHARS = 200
NOTE_CHARS = 1000


def _unit_and_notes(unit: str | None, notes: list[str]) -> dict[str, Any]:
    """Return both cut, as they can quote text of an input file."""
    return {
        "unit": None if unit is None else cut(unit, CELL_CHARS),
        "notes": [cut(note, NOTE_CHARS) for note in notes],
    }


def _lint(rendered: ChartRenderResponse) -> dict[str, Any]:
    """Return the drawn chart's lint with its first rows."""
    lint = rendered.lint.model_dump(mode="json")
    lint |= _unit_and_notes(lint["unit"], lint["notes"])
    if (names := lint.get("series_names")) is not None:
        kept = capped(names, MAX_SERIES, noun="series names")
        lint["series_names"] = [cut(name, SERIES_NAME_CHARS) for name in kept.rows]
        if kept.note:
            lint["notes"] = [*lint["notes"], kept.note]
    lint["sample"] = row_sample(rendered.data)
    return lint


@effects.tool(toolset, touches=frozenset({"documents"}), part=ChartPart)
async def create_chart(
    ctx: RunContext[TurnDeps],
    definition: dict[str, Any],
    title: str | None = None,
) -> dict[str, Any]:
    """Validate a chart definition, draw it in the chat and store the chart.

    `definition` is an object: `source` (the chart kind), `networks` (record
    paths from list_networks, in the order the chart draws them) or `files`,
    and what the kind takes beside them (`form`, `query`, `style` and so on).
    `chart_reference` lists that for a kind; a definition from
    `describe_network`, a topic card or `read_chart` is passed as it is. A
    refusal names the field or rule to change and stores nothing; fix the
    definition and call again. `title` names the chart, else its definition
    does. The result's `address`, `chart:<uuid>@<n>`, is the chart as drawn
    here; its `directive` is a `::chart{...}` line citing the chart, to paste
    as is into a finding or a message, and it shows the chart's later changes.
    To change the chart, call `adjust_chart` on its address; the directive's
    own attributes are for the frame (title, subtitle, caption, credit, width).
    The result also carries `lint`: the encoding the chart resolved to (x,
    series, series_count, points, unit), notes about anything collapsed and the
    first rows the chart drew. Read it to check the chart says what you intend
    before you quote it.
    """
    try:
        typed = _definition(definition)
        rendered = await calls.acall(
            ctx.deps,
            lambda db, access: render_chart_written(db, access.project, typed),
            action="create_chart",
            write=False,
        )
        drawn = await calls.call(
            ctx.deps,
            lambda db, access: documents.create(
                db,
                access,
                "chart",
                (title or "").strip()[:NAME_MAX] or None,
                ChartBody(definition=rendered.definition),
                message_id=ctx.deps.message_id,
                listed=False,
            ),
            action="create_chart",
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return {
        "address": str(Address(surface=drawn.address, version=drawn.version.number)),
        "directive": cite_directive(drawn.address),
        "definition": definition_payload(rendered.definition),
        "title": drawn.name,
        "lint": _lint(rendered),
        "project_id": ctx.deps.project.project_id,
    }


_SAMPLE_ROWS = 20


async def draw_table(
    deps: TurnDeps, definition: TableDefinition, *, action: str
) -> dict[str, Any]:
    """Run a table's query: its columns, counts and first rows, or an `error` result."""
    try:
        rendered = await calls.acall(
            deps,
            lambda db, access: render_table_request(db, access.project, definition),
            action=action,
            write=False,
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    drawn = rendered.model_dump(mode="json")
    return {
        "columns": [
            {**column, "name": cut(column["name"], CELL_CHARS)}
            for column in drawn["columns"]
        ],
        "total_rows": rendered.total_rows,
        **_unit_and_notes(rendered.unit, rendered.notes),
        "sample": [
            [cut(v, CELL_CHARS) if isinstance(v, str) else v for v in row]
            for row in drawn["rows"][:_SAMPLE_ROWS]
        ],
    }


@effects.tool(toolset, touches=frozenset({"documents"}), part=TablePart)
async def create_table(
    ctx: RunContext[TurnDeps],
    definition: TableDefinition,
    title: str | None = None,
    caption: Note | None = None,
) -> dict[str, Any]:
    """Run a table's query, show the rows in the chat and store the table.

    `definition` is `{"source": "statistics", "query": {...}, "networks": [...]}`
    for a statistic in long form, `networks` as for create_chart, or
    `{"source": "table", "files": [path], "query": {...}}` for the rows of one
    CSV or NetCDF file. A refusal names what to change and stores nothing.
    `title` names the table, else its statistic, variable or file does.

    The result has the table's pinned `address`, `table:<uuid>@<n>`, its
    `title`, `definition`, `columns`, `total_rows`, `unit`, `notes` and
    `sample`, the first rows with long text cut. Read them before you quote a number.
    """
    drawn = await draw_table(ctx.deps, definition, action="create_table")
    if "error" in drawn:
        return drawn
    try:
        made = await calls.call(
            ctx.deps,
            lambda db, access: documents.create(
                db,
                access,
                "table",
                (title or "").strip()[:NAME_MAX] or None,
                TableBody(definition=definition, caption=caption),
                message_id=ctx.deps.message_id,
                listed=False,
            ),
            action="create_table",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return {
        "address": str(Address(surface=made.address, version=made.version.number)),
        "title": made.name,
        "definition": definition.model_dump(mode="json", exclude_unset=True),
        "project_id": ctx.deps.project.project_id,
        **drawn,
    }


@effects.tool(toolset, touches=frozenset({"boards", "documents"}), part=ChartPart)
async def adjust_chart(
    ctx: RunContext[TurnDeps],
    address: str,
    definition: dict[str, Any],
    caption: Note | None = None,
    scope: str = "everywhere",
) -> dict[str, Any]:
    """Change the chart an address shows and draw the result in the chat.

    `address` is any address `read_chart` takes. `definition` is the whole new
    definition, as for create_chart, not a patch. Leave `caption` out to keep
    the current one; a new one also replaces the caption of a report line you
    name.

    `scope` is "everywhere", which changes every place showing the chart that is
    not pinned to an older version, or the address of one place, which gives
    that place alone a copy: a board figure, a report line, or in a chat the
    `chart:<uuid>@<n>` passed as `address`.

    The change is saved at once; a refusal names what to fix and changes
    nothing. The result has the chart's new pinned `address`, its `title`,
    `definition` and `directive`, `copied` (only `scope` changed), `uses` (the
    other places that showed the chart) and `lint` as for create_chart.
    """

    def read(
        db: "Session", access: "Access"
    ) -> tuple[Address, Address | None, str | None]:
        target, place = Address.parse(address), _scope(scope)
        if caption is not None:
            return target, place, caption
        shown = pointers.resolve_chart(db, access, target, draw_hidden=True)
        if shown.place is not None:
            # A board slot or a report line shows a caption the chart may not have.
            shown = pointers.resolve_chart(db, access, shown.address, draw_hidden=True)
        return target, place, shown.caption

    try:
        typed = _definition(definition)
        target, place, kept = await calls.call(
            ctx.deps, read, action="adjust_chart", write=False
        )
        rendered = await calls.acall(
            ctx.deps,
            lambda db, access: render_chart_written(db, access.project, typed),
            action="adjust_chart",
            write=False,
        )
        adjusted = await calls.call(
            ctx.deps,
            lambda db, access: pointers.adjust_chart(
                db,
                access,
                target,
                ChartBody(definition=rendered.definition, caption=kept),
                scope=place,
                message_id=ctx.deps.message_id,
                session_id=ctx.deps.session_id,
                recaption=caption is not None,
            ),
            action="adjust_chart",
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    for document_id, action in adjusted.documents.items():
        ctx.deps.turn_changes.note_document(document_id, action)
    for row in adjusted.rows:
        ctx.deps.turn_changes.note_row(row)
    return {
        "address": adjusted.address,
        "directive": cite_directive(Address.parse(adjusted.address).surface),
        "definition": definition_payload(rendered.definition),
        "title": adjusted.title,
        "copied": adjusted.copied,
        "uses": [
            use.model_dump(mode="json", exclude={"session_id"}, exclude_none=True)
            for use in adjusted.uses
        ],
        "lint": _lint(rendered),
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


DESCRIBED_CAP = 100
DIMS_CAP = 8
# The lists of a file description that grow with the file, and what each holds.
_DESCRIBED_LISTS = {
    "variables": "variables",
    "coords": "coordinates",
    "attrs": "attributes",
    "columns": "columns",
    "properties": "properties",
    "numeric": "numeric properties",
}


@effects.tool(toolset, touches=frozenset())
async def describe_file(ctx: RunContext[TurnDeps], path: str) -> dict[str, Any]:
    """Describe one NetCDF, GeoTIFF, GeoJSON or CSV project file before drawing it.

    `path` is project-relative; the suffix picks the kind. A NetCDF file lists
    its variables (dims, shape, long_name, units), coordinate ranges and
    attributes; a GeoTIFF (`raster` kind) its bands, dtype, crs, width, height,
    pixel_size, bounds, bbox in lon/lat, nodata, block_bytes and, for an integer
    raster whose blocks are not too large to read, its most frequent values with
    counts (`values`, `values_truncated`); a GeoJSON
    file its geometry types, feature count, property names (`numeric` lists
    those holding numbers), bbox and crs; a CSV
    file its columns with dtypes, row count and five sample rows. Call it
    before `create_chart` on a file, to read the names a query must use. A file
    the hub does not hold yet returns its `state` and a hint for the next step.
    A long list comes back in part, and `truncated` then gives its `total` and
    a `note`; for `dims` the `total` is that of the variable with the most.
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
    return _capped_description(described.model_dump(mode="json"))


def _capped_description(described: dict[str, Any]) -> dict[str, Any]:
    """Cut each long list of a file's description, naming the cut ones."""
    truncated = {}
    widest = 0
    for variable in described.get("variables") or []:
        dims = capped(variable["dims"], DIMS_CAP, noun="dimensions of a variable")
        if not dims.hidden:
            continue
        variable["dims"] = dims.rows
        variable["shape"] = variable["shape"][:DIMS_CAP]
        if dims.total > widest:
            widest = dims.total
            truncated["dims"] = {"total": dims.total, "note": dims.note}
    for field, noun in _DESCRIBED_LISTS.items():
        items = described.get(field)
        if items is None:
            continue
        keyed = isinstance(items, dict)
        kept = capped(list(items.items()) if keyed else items, DESCRIBED_CAP, noun=noun)
        if kept.hidden:
            described[field] = dict(kept.rows) if keyed else kept.rows
            truncated[field] = {"total": kept.total, "note": kept.note}
    if not truncated:
        return described
    if "columns" in truncated:
        names = [column["name"] for column in described["columns"]]
        described["sample"] = [
            {name: row[name] for name in names} for row in described["sample"]
        ]
    return {**described, "truncated": truncated}


@effects.tool(toolset, touches=frozenset({"boards", "documents"}), part=ChartRefPart)
async def place_charts(
    ctx: RunContext[TurnDeps],
    items: Annotated[list[dict[str, Any]], Field(max_length=MAX_PLACED)],
    network: str | None = None,
    compare: str | None = None,
    inputs: str | None = None,
    file: str | None = None,
) -> dict[str, Any]:
    """Put figures on a board, where the user finds them again.

    The board is a network's Results board, a run folder's Inputs board, a
    run's Compare board or a project file's board.

    Give exactly one target. `network` is the record path from list_networks.
    `inputs` is a run folder, as list_networks and get_run_status name it under
    `run_folder`: its Inputs board fills itself with the model's input figures over the
    folder's files, and takes further file-bound definitions only (as
    create_chart returns for a file). A network's Results board refuses them.
    `compare` is a run's uuid: its Compare board takes compare-source
    definitions only. Its entries are the `entry_id`s `get_run_status` lists
    under `compare`. `file` is a project path: its board takes file-bound
    definitions that draw this file; a window or join may read another.
    Each item is an object: a definition, an entry or an address, at most 20 in
    one call. A definition
    item carries a `definition` (as for create_chart) and an optional `caption`.
    An address item is `{"address": "chart:<uuid>"}` and places an existing
    chart: the board shows that same chart and follows its newest version,
    nothing is copied. A chart already on the board answers `existing` true. A
    pinned `chart:<uuid>@<n>` is taken only where version n reads like the
    newest; no other address form is placed. An entry item is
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
        match (network, compare, inputs, file):
            case (str(), None, None, None):
                kind, scope_id = "results", network
            case (None, str(), None, None):
                kind, scope_id = "compare", str(calls.uuid_arg(compare, "compare"))
            case (None, None, str(), None):
                kind, scope_id = "inputs", inputs
            case (None, None, None, str()):
                kind, scope_id = "figure", file
            case _:
                msg = "give exactly one of network, compare, inputs and file"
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
        if p.row is not None:
            ctx.deps.turn_changes.note_row(p.row)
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
async def read_chart(ctx: RunContext[TurnDeps], address: str) -> dict[str, Any]:
    """Read back the chart an address shows.

    Use it to change one thing and keep the rest.

    `chart:<uuid>` is a chart's newest version, `chart:<uuid>@<n>` version n,
    as a create_chart result names it. `network:<path>#results/<item>`,
    `inputs:<folder>#inputs/<item>`, `run:<id>#inputs/<item>`,
    `run:<id>#compare/<item>` and `file:<path>#figure/<item>` are figures on a
    board; the item is a slug or an `entry_id`.
    `report:<uuid or slug>#charts/<id>` is the `::chart` line of a report with
    that `id` attribute. The result is the chart's `address`, its `place` (the
    board or report figure asked for), `version` and `newest` (null for a board
    figure nobody changed), `title`, `caption`, `definition`, `frame` (what a
    report line sets) and the `directive` line. To change the chart, send its
    address and the whole new definition to `adjust_chart`. Check the returned
    title matches the chart you mean.
    """
    try:
        return await calls.call(
            ctx.deps,
            lambda db, access: chart_readback.read_chart_action(db, access, address),
            action="read_chart",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
