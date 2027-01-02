"""The networks family: listing the project's networks and their conversion state."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.output import capped, cut
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.boards import Board, BoardFigure
from pypsa_app.backend.schemas.catalogue import NetworkCatalogue
from pypsa_app.backend.schemas.directive import network_ref
from pypsa_app.backend.schemas.network import NetworkEntry
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.charts.profile import network_catalogue
from pypsa_app.backend.services.networks.records import (
    open_network,
    record_source,
    script_source,
)
from pypsa_app.backend.services.networks.scan import (
    list_networks as list_project_networks,
)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="networks")

NETWORKS_CAP = 200
TEXT_CHARS = 200
CONVERTING_NOTE = (
    "The network is being prepared, which takes a moment. Call describe_network again."
)


def available(deps: TurnDeps) -> bool:
    """Show the network listing on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available)


@effects.tool(toolset, touches=frozenset())
async def list_networks(ctx: RunContext[TurnDeps], prefix: str = "") -> dict[str, Any]:
    """List the project's networks: path, name and conversion state.

    A network is identified by its project-relative record `path`; every
    network tool takes that path. `source_path` is the file a script opens with
    `pypsa.Network`, absent when there is none. Only `ready` entries can be
    queried, plotted or cited (they carry a `ref`). An `available` entry is not
    converted yet: call `describe_network`, which starts the conversion, before
    any of those; a script can open its `source_path` already. A `converting`
    entry is still being converted, a `failed` one carries its `error`. `run_id`
    names the run that produced it, when known. `run_folder` names the run folder
    of a solved result of the model; `place_charts` takes it as `inputs` for that
    run's Inputs board.

    Returns `total`, `rows` and `note`: at most 200 rows, and a note when some
    are left out. `prefix` keeps only the paths that start with it, such as
    `results/`, and `total` counts those. A long `name` or `error` is cut.
    """

    def read(db: Session, access: Access) -> list[NetworkEntry]:
        return [
            entry.model_copy(
                update={"source_path": script_source(access.project, entry.source_path)}
            )
            for entry in list_project_networks(db, access.project).data
            if entry.path.startswith(prefix)
        ]

    try:
        listing = await calls.call(ctx.deps, read, action="list_networks", write=False)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    entries = [entry.model_dump(mode="json") for entry in listing]
    shown = capped(
        entries,
        NETWORKS_CAP,
        noun="networks",
        hint="Pass `prefix`, a path prefix such as `results/`, to list the rest.",
    )
    rows: list[dict[str, Any]] = []
    for entry in shown.rows:
        item = {k: entry[k] for k in ("path", "state", "name") if k in entry}
        for key in ("source_path", "error", "run_id", "run_folder"):
            if entry.get(key) is not None:
                item[key] = entry[key]
        for key in ("name", "error"):
            if key in item:
                item[key] = cut(item[key], TEXT_CHARS)
        if entry["state"] == "ready":
            item["ref"] = network_ref(entry["path"])
        rows.append(item)
    return {"total": shown.total, "rows": rows, "note": shown.note}


@effects.tool(toolset, touches=frozenset())
async def describe_network(ctx: RunContext[TurnDeps], path: str) -> dict[str, Any]:
    """Describe one network: its profile and the charts it can draw.

    One that is not converted yet is asked for and returns `state` `converting`
    with a `note` instead: call again after a moment.

    Answers composition questions without a query: solved or not, periods,
    horizon, snapshot step, bus carriers with their buses and load, storage,
    and the CO2 bus and limit. `entries` lists the catalogue charts; each
    carries either a `definition` or a `skipped` reason (e.g. `UNSOLVED`,
    `NO_LOAD`). Copy a definition into `create_chart` as is, or edit it
    first, to draw that chart. A figure the board shows carries its `address`:
    `chart:<uuid>` where it has a chart of its own, which `place_charts` takes to
    put it on another board, else its place on this board. An entry's `entry_id`
    is what a `place_charts` entry item takes (`hidden: true` marks a chart the
    user removed from the board; its `entry_id` is then the slug, and placing it
    restores it). `board` lists the figures placed beyond the catalogue.
    `source_path` is the file a script opens with `pypsa.Network`, absent when
    there is none.
    """

    def read(db: Session, access: Access) -> tuple[NetworkCatalogue, Board, str | None]:
        record = open_network(db, access.project, path)
        return (
            network_catalogue(record, path),
            boards.board(db, access, "results", path),
            record_source(access.project, record),
        )

    try:
        catalogue, board, source_path = await calls.call(
            ctx.deps, read, action="describe_network", write=False
        )
    except CallError as e:
        if e.code == ErrorCode.NETWORK_CONVERTING:
            return {"path": path, "state": "converting", "note": CONVERTING_NOTE}
        return await calls.error_result(ctx.deps, e)

    def address(figure: BoardFigure) -> str:
        if figure.document is not None:
            return figure.document.address
        return str(boards.address_of("results", board.scope_id, figure.entry_id))

    slots = {f.slug: f for f in board.figures if f.slug is not None}
    hidden = {h.slug for h in board.hidden}
    entries = []
    for entry in catalogue.entries:
        item = entry.model_dump(mode="json", exclude_none=True)
        if entry.slug in hidden:
            item["entry_id"] = entry.slug
            item["hidden"] = True
        elif entry.slug in slots:
            figure = slots[entry.slug]
            item["entry_id"] = figure.entry_id
            item["address"] = address(figure)
            if figure.origin == "adjusted":
                item["definition"] = figure.definition.model_dump(
                    mode="json", exclude_none=True
                )
        entries.append(item)
    result: dict[str, Any] = {
        "profile": catalogue.profile.model_dump(mode="json"),
        "entries": entries,
        "board": [
            {
                "entry_id": f.entry_id,
                "title": f.title,
                "origin": f.origin,
                "address": address(f),
            }
            for f in board.figures
            if f.slug is None
        ],
    }
    if source_path is not None:
        result["source_path"] = source_path
    return result
