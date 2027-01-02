"""The Katalog's tools: list its solved runs and attach one to the project."""

from dataclasses import asdict
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import anchor_matches
from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.katalog import KatalogRun, RunFile
from pypsa_app.backend.services.katalog import attach
from pypsa_app.backend.services.katalog.attached import (
    AttachedRun,
    list_runs,
    standing,
)
from pypsa_app.backend.services.katalog.index import IndexView

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="katalog")

_SUMMARY_FIELDS = (
    "countries",
    "regions",
    "resolution",
    "sectors",
    "foresight",
    "horizons",
    "carbon",
)


def available(deps: TurnDeps) -> bool:
    """Show the tools once the project is bound to a model.

    They stay with the Katalog off, to say why nothing is listed.
    """
    return deps.project.model_id is not None


instructions = family.instructions(toolset, available)


def _file_row(file: RunFile) -> dict[str, Any]:
    record = 0 if file.record is None else sum(p.size for p in file.record.files)
    return {
        "path": file.path,
        "horizon": file.horizon,
        "size": file.size,
        "size_with_record": file.size + record,
    }


def _held(attached: AttachedRun, view: IndexView) -> dict[str, Any]:
    state, reason = standing(attached, view)
    return {
        "version": attached.run.version,
        "files": attached.files,
        "standing": state,
        "reason": reason,
    }


def _row(
    run: KatalogRun,
    attached: AttachedRun | None,
    view: IndexView,
    wanted: list[str],
    pin: str | None,
) -> dict[str, Any]:
    files = [_file_row(file) for file in run.files]
    return {
        "id": run.id,
        "version": run.version,
        "title": run.title,
        "description": run.description,
        **{name: getattr(run, name) for name in _SUMMARY_FIELDS},
        "weather_year": run.weather_year,
        "provides": run.provides,
        "missing": [q for q in wanted if q not in run.provides],
        "limitations": run.limitations,
        "known_issues": run.known_issues,
        "contributor": run.contributor,
        "source_commit": run.source.commit[:8],
        "stale_ref": pin is not None and not anchor_matches(pin, run.source.commit),
        "files": files,
        "total_size": sum(f["size_with_record"] for f in files),
        "attached": None if attached is None else _held(attached, view),
    }


@effects.tool(toolset, touches=frozenset())
async def find_runs(
    ctx: RunContext[TurnDeps], topic_id: str | None = None
) -> dict[str, Any]:
    """List the Katalog's solved runs of the project's model.

    `katalog` says whether the list is fresh, stale, missing or off, and `note`
    why. One row per run: what it is, its weather year, the quantity ids it
    `provides`, its `limitations` and `known_issues`, its `contributor`, the
    source commit it was solved on (`stale_ref` when that is not the model's
    pin), its `files` with their sizes in bytes, and `attached`: the version and
    files this project holds and how that version stands, or null. With a
    topic, `missing` are the topic's quantities the run does not provide, and
    the runs missing fewest come first.

    Args:
        topic_id: The topic whose quantities the runs should provide, if any.
    """
    deps = ctx.deps
    knowledge = deps.knowledge
    wanted: list[str] = []
    if topic_id is not None:
        if knowledge is None:
            msg = "There is no knowledge base for topics, so leave topic_id out."
            raise ModelRetry(msg)
        with family.model_facing():
            topic, _ = knowledge.topic(topic_id, strict=False)
        wanted = [ref.id for ref in topic.quantities]
    model = deps.project.model_id
    try:
        view, attached_here = await calls.call(
            deps,
            lambda _db, access: list_runs(access),
            action="find_runs",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    held = {a.run.id: a for a in attached_here}
    listed = [] if view.index is None else view.index.runs
    runs = {r.id: r for r in listed if r.model == model}
    for run_id, attached in held.items():
        if attached.run.model == model:
            runs.setdefault(run_id, attached.run)
    pin = None if knowledge is None else knowledge.pin
    rows = [_row(run, held.get(run.id), view, wanted, pin) for run in runs.values()]
    return {
        "katalog": view.state,
        "note": view.note,
        "runs": sorted(rows, key=lambda row: (len(row["missing"]), row["id"])),
    }


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def attach_run(
    ctx: RunContext[TurnDeps],
    run: str,
    files: list[str] | None = None,
    replace: bool = False,  # noqa: FBT001, FBT002 - a tool argument
) -> dict[str, Any]:
    """Attach a Katalog run's solved networks to this project, under `katalog/<run>/`.

    What the project holds already is left alone, and so is an attached older
    version. The result lists the paths `placed` and `present`, the `unconverted`
    networks, which `describe_network` opens first, the `version` the project
    holds and its `standing`, with a `note` when that needs telling.

    Args:
        run: A run's id from `find_runs`.
        files: File paths as `find_runs` gives them, all of the run's without it.
        replace: Set only when the user asked for the newer version of an
            attached run, and in no other case.
    """
    try:
        result = await calls.call(
            ctx.deps,
            lambda db, access: attach.attach_run(
                db, access, run, files, replace=replace
            ),
            action="attach_run",
        )
    except CallRefusal as e:
        live = calls.live_run_error(e)
        if live is None:
            return await calls.error_result(ctx.deps, e)
        return {"error": live}
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return asdict(result)
