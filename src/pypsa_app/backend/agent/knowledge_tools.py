"""Retrieval tools over the assistant's knowledge base, one card per call.

They come with the card index that closes the stable instruction prefix.

Each tool reads the turn's bound `Knowledge` handle. A handle without a model
is general-only: every card is listed and uncovered. The card tools return the
composed card: the general concept, then the model's frontmatter and `##` prose,
one `##` heading per part: Approach, Trade-offs and Limitations for a topic;
Approach, Mechanism and Not covered for a carrier; What and Notes for a method.
"""

import functools
import logging
import re
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import (
    CARRIER_BOOKS,
    Carrier,
    CarrierBook,
    Deliverable,
    Knowledge,
    KnowledgeError,
    Method,
    Registry,
    Topic,
    UserInput,
    anchor_matches,
)
from knowledge.quantities import ANALYSIS_DIR
from knowledge.runs import SUMMARY_FIELDS, ConfigEntry, RunEntry, config_status
from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.family import model_facing
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.questions import (
    ChoiceDraft,
    ChoiceOption,
    NumberDraft,
    NumberField,
    NumberPreset,
    QuestionDraft,
    TextDraft,
)
from pypsa_app.backend.services.charts.recipes import (
    FilledFile,
    NetworkSet,
    RunFolderSubject,
    filled_files,
    recipe,
)
from pypsa_app.backend.services.projects.files import file_names
from pypsa_app.backend.services.projects.project import model_listing
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="knowledge")

# A sentence ends at . ! or ? followed by a capital, a digit or a bracket, so
# "e.g. the" stays one sentence.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")


def available(deps: TurnDeps) -> bool:
    """Show the retrieval tools once the turn has a knowledge handle.

    A project without a model carries the general-only handle, so this holds.
    """
    return deps.knowledge is not None


instructions = family.instructions(toolset, available)


def _trigger(text: str, cap: int = 160) -> str:
    """Return the first sentence of `text`.

    It is cut at a word boundary past `cap` characters.
    """
    sentence = _SENTENCE_END.split(" ".join(text.split()), maxsplit=1)[0]
    if len(sentence) <= cap:
        return sentence
    cut = sentence[: cap - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:.") + "…"


def _what(method: Method) -> str:
    """Return what a method does: the model's `What`, else the general concept."""
    return method.prose.get("What") or method.concept or ""


def card_index(knowledge: Knowledge) -> str:
    """One line per general card, an uncovered one marked for the handle's model.

    Without a model the index is the general tree.
    """
    mark = f" [no {knowledge.model} section]" if knowledge.model else ""

    def line(card: Topic | Carrier | Method, text: str) -> str:
        return f"- {text}{'' if card.covered else mark}"

    groups = {
        "Topics": [
            line(t, f"{t.id}: {t.title} — {_trigger(t.question)}")
            for t in knowledge.topics()
        ],
        "Carriers": [
            line(
                c,
                f"{c.id} [{c.book}]: {c.title} → {c.part_of}"
                if c.part_of
                else f"{c.id} [{c.book}]: {c.title} — {_trigger(c.summary)}",
            )
            for c in knowledge.carriers()
        ],
        "Methods": [
            line(
                m,
                f"{m.id}: {m.title}{f' ({m.family})' if m.family else ''}"
                + (f" — {_trigger(what)}" if (what := _what(m)) else ""),
            )
            for m in knowledge.methods()
        ],
    }
    blocks = [
        "\n".join([f"{name}:", *lines]) for name, lines in groups.items() if lines
    ]
    if not blocks:
        return ""
    cards = "\n\n".join(blocks)
    if knowledge.model is None or knowledge.pin is None:
        return TREE.render("knowledge-index-general", cards=cards)
    return TREE.render(
        "knowledge-index", model=knowledge.model, pin=knowledge.pin, cards=cards
    )


def index_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the card index, built once per turn since every model request asks again.

    A card that fails to parse drops the index with a warning; the tools still
    surface the error when the model opens that card.
    """
    deps = ctx.deps
    if not available(deps):
        return None
    if deps.knowledge_index is None:
        try:
            deps.knowledge_index = card_index(_handle(deps))
        except KnowledgeError:
            logger.warning("knowledge card index not built", exc_info=True)
            deps.knowledge_index = ""
    return deps.knowledge_index or None


def _handle(deps: TurnDeps) -> Knowledge:
    """Return the turn's handle.

    The gate guarantees it whenever a tool is offered.
    """
    knowledge = deps.knowledge
    assert knowledge is not None  # noqa: S101 - the toolset hides without a handle
    return knowledge


def _need_model(deps: TurnDeps, what: str) -> Knowledge:
    """Return the handle, or a tool error when the turn has no model.

    `what` is per model.
    """
    knowledge = _handle(deps)
    if knowledge.model is None:
        msg = f"No model is bound, so there are no {what}. Say so to the user."
        raise ModelRetry(msg)
    return knowledge


@effects.tool(toolset, touches=frozenset())
async def list_topics(ctx: RunContext[TurnDeps]) -> list[dict[str, str | bool]]:
    """List every knowledge-base topic, flagged when it covers this session's model.

    Each row carries the question the topic answers and `covered`, whether the
    session's model has a section for it (never true without a model). Start
    here when scoping a study.
    """
    with family.model_facing():
        return [
            {
                "id": topic.id,
                "title": topic.title,
                "question": topic.question,
                "covered": topic.covered,
            }
            for topic in _handle(ctx.deps).topics()
        ]


def _uncovered(knowledge: Knowledge, text: str) -> dict[str, Any]:
    """Return the concept of a card the bound model has no section for.

    It comes with the note.
    """
    if knowledge.model is None:
        note = (
            "No model is bound, so this card has no model section; answer from "
            "the concept and say there are no model specifics."
        )
    else:
        note = (
            f"{knowledge.model} has no section for this card; answer from the "
            "concept and say the model has no specifics."
        )
    return {"card": text, "note": note}


TYPICAL = "typical"


def _deliverable(item: Deliverable) -> dict[str, Any] | None:
    """Return a deliverable as the chart or table the assistant produces from it.

    A recipe figure carries the recipe's `definition` without its networks, a
    file figure a ready table chart `definition`, a table its `file` and
    `columns`. A figure whose recipe the app does not have is left out.
    """
    found: dict[str, Any] = {
        "id": item.id,
        "kind": item.kind,
        "title": item.title,
        "shows": item.shows,
    }
    if item.recipe is not None:
        try:
            found_recipe = recipe(item.recipe)
        except KeyError:
            return None
        built = found_recipe.build(NetworkSet(("<network-1>", "<network-2>")))
        if isinstance(built, str):
            return None
        return {
            **found,
            "recipe": found_recipe.slug,
            "role": found_recipe.role,
            "definition": {
                "source": built.source,
                "form": built.form,
                "query": built.query.model_dump(mode="json", exclude_unset=True),
            },
        }
    if item.chart is not None:
        definition: dict[str, Any] = {
            "source": "table",
            "form": item.chart.form,
            "files": [item.file],
            "query": dict(item.chart.query),
        }
        if item.chart.facet is not None:
            definition["facet"] = item.chart.facet
        return {**found, "definition": definition}
    return {**found, "file": item.file, "columns": list(item.columns)}


def ask_draft(item: UserInput) -> QuestionDraft:
    """Return a topic's user input as the question card that asks it.

    The source joins the hint. A number's default is the preset the card opens
    with: its one preset, tagged typical, or among several the one equal to it,
    tagged typical unless the card tags it.
    """
    hint = " ".join(
        part
        for part in (item.hint, f"Source: {item.source}." if item.source else None)
        if part
    )
    common: dict[str, Any] = {
        "key": item.key,
        "question": item.question,
        "hint": hint or None,
    }
    if item.kind == "choice":
        return ChoiceDraft(
            kind="choice",
            **common,
            options=[ChoiceOption(**option.model_dump()) for option in item.options],
            multiple=item.multiple,
        )
    if item.kind == "text":
        return TextDraft(kind="text", **common, readings=list(item.readings))
    presets = [
        NumberPreset(
            value=preset.value,
            tag=preset.tag or (TYPICAL if preset.value == item.default else None),
            default=preset.value == item.default,
        )
        for preset in item.presets
    ]
    if not presets and not item.fields and item.default is not None:
        presets = [NumberPreset(value=item.default, tag=TYPICAL, default=True)]
    return NumberDraft(
        kind="number",
        **common,
        presets=presets,
        fields=[NumberField(**field.model_dump()) for field in item.fields],
        unit=item.unit,
    )


# Frontmatter keys of a general topic that `get_topic_card` returns as data.
_AS_DATA = frozenset({"user_inputs", "deliverables"})
_TOP_KEY = re.compile(r"^([A-Za-z_][\w-]*):")


def _card_text(text: str) -> str:
    """Return a general topic card without the frontmatter blocks returned as data."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return text
    kept, skipping = [lines[0]], False
    for number, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            return "".join(kept + lines[number:])
        key = _TOP_KEY.match(line)
        if key:
            skipping = key.group(1) in _AS_DATA
        if not skipping:
            kept.append(line)
    return text


def _no_section(knowledge: Knowledge) -> str:
    if knowledge.model is None:
        return (
            "No model is bound, so this topic has no model approach; the "
            "deliverables and inputs still say what an answer consists of."
        )
    return (
        f"{knowledge.model} has no approach for this topic; do not carry another "
        "model's over."
    )


async def get_topic_card_impl(deps: TurnDeps, topic_id: str) -> dict[str, Any]:
    """Return the body of `get_topic_card`."""
    knowledge = _handle(deps)
    with family.model_facing():
        topic, section = knowledge.topic(topic_id, strict=False)
    found: dict[str, Any] = {
        "card": _card_text(topic.general_text),
        "deliverables": [
            shown
            for item in topic.deliverables
            if (shown := _deliverable(item)) is not None
        ],
        "asks": [
            ask_draft(item).model_dump(exclude_none=True) for item in topic.user_inputs
        ],
        "covered": section is not None,
    }
    if section is None:
        found["note"] = _no_section(knowledge)
    return found


@effects.tool(toolset, touches=frozenset())
async def get_topic_card(ctx: RunContext[TurnDeps], topic_id: str) -> dict[str, Any]:
    """Open one topic: the question, and what an answer to it consists of.

    `card` is the general card, free of any model: the question, the `quantities`
    that answer it, its `analysis` method and the concept; its inputs and
    deliverables come as data beside it. `deliverables` are the
    figures and tables of the answer: one with a `recipe` is drawn from networks
    with that recipe's `definition` (`source`, `form`, `query`; add the
    networks); one with a `definition` is a chart definition to pass on as it is
    once its file exists; a table names its `file` and `columns`. `asks` are the
    questions only the user can answer, ready to ask as they are, typical values
    preselected. `covered` says whether the session's model has an approach for
    the topic.

    Args:
        topic_id: The topic's id from `list_topics`.
    """
    return await get_topic_card_impl(ctx.deps, topic_id)


async def get_topic_approach_impl(deps: TurnDeps, topic_id: str) -> dict[str, Any]:
    """Return the body of `get_topic_approach`, shared with the bundle reviewer."""
    knowledge = _handle(deps)
    with family.model_facing():
        topic, section = knowledge.topic(topic_id, strict=False)
    if section is None:
        return {"card": None, "note": _no_section(knowledge)}
    return {"card": topic.model_text}


@effects.tool(toolset, touches=frozenset())
async def get_topic_approach(
    ctx: RunContext[TurnDeps], topic_id: str
) -> dict[str, Any]:
    """Read how this session's model answers a topic with a run of its own.

    `card` is the model's side of the topic: the methods it leans on, its
    defaults and questions, then Approach, Trade-offs and Limitations. Read the
    three sections first and tell the user what the model cannot do. `card` is
    null with a `note` when the model has no approach for the topic.

    Args:
        topic_id: The topic's id from `list_topics`.
    """
    return await get_topic_approach_impl(ctx.deps, topic_id)


def _files_in(run: RunEntry, model: str | None, workdir: Path | None) -> str | None:
    """Where a run's solved files are: `project`, `instance` or nowhere.

    `project` when the project holds every file at the size the run states, the
    cheap sign of the solved file and not a cut-off copy or another run's
    output. Else `instance` when the model's folder among the instance's
    registered runs holds them, from where they can be brought into the
    project. Else None.
    """
    if not run.files:
        return None
    runs = settings.registered_runs_path
    shared = runs / model if runs is not None and model else None
    for root, name in ((workdir, "project"), (shared, "instance")):
        if root is not None and all(_holds(root / f.path, f.size) for f in run.files):
            return name
    return None


def _run_row(
    run: RunEntry, knowledge: Knowledge, workdir: Path | None
) -> dict[str, Any]:
    pin = knowledge.pin
    return {
        "name": run.id,
        "ref": None if run.workflow_ref is None else run.workflow_ref[:8],
        "weather_year": run.weather_year,
        "status": run.status,
        "horizons": run.horizons,
        "files": [f.path for f in run.files],
        "files_in": _files_in(run, knowledge.model, workdir),
        "known_issues": list(run.known_issues),
        "stale_ref": run.workflow_ref is not None
        and pin is not None
        and not anchor_matches(pin, run.workflow_ref),
    }


def _holds(path: Path, size: int) -> bool:
    """Whether `path` is a file of the size the run entry states."""
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def _config_row(
    config: ConfigEntry,
    runs: list[RunEntry],
    wanted: list[str],
    knowledge: Knowledge,
    workdir: Path | None,
) -> dict[str, Any]:
    provides = config.provides or []
    return {
        "id": config.id,
        "title": config.title,
        "description": config.description,
        **{name: getattr(config, name) for name in SUMMARY_FIELDS},
        "based_on": config.based_on,
        "changes": [change.model_dump() for change in config.changes],
        "provides": provides,
        "missing": [q for q in wanted if q not in provides],
        "limitations": list(config.limitations),
        "estimate": config.estimate.model_dump(exclude_none=True),
        "status": config_status(runs),
        "runs": [_run_row(run, knowledge, workdir) for run in runs],
    }


_STATUS_ORDER = ("solved", "solving", "proposed")


@effects.tool(toolset, touches=frozenset())
async def find_runs(
    ctx: RunContext[TurnDeps], topic_id: str | None = None
) -> list[dict[str, Any]]:
    """List the model's registered setups and their solved runs, best fit first.

    One row per config: what it is (`description`, countries, regions,
    resolution, sectors, foresight, horizons, carbon), `based_on` and `changes`
    for a variation of another config, the quantity ids it `provides`, its
    `limitations`, the `estimate` of one execution and its `status`. With a
    topic, `missing` are the topic's quantities the config does not provide, and
    rows are sorted by fewest missing, solved first. `runs` are its executions:
    weather year, status, horizons and solved `files`; `files_in` says where
    those files are: `project` when this project holds them, `instance` when
    they first have to be brought into it, and null when they are not here;
    `ref` is the workflow commit it was solved on, and
    `stale_ref` marks one that is not the model's pin. Answer from a solved run
    before proposing a new one.

    Args:
        topic_id: The topic whose quantities the runs should provide, if any.
    """
    knowledge = _need_model(ctx.deps, "registered configs or runs")
    workdir = Path(ctx.deps.project.workdir) if ctx.deps.project.workdir else None
    with family.model_facing():
        wanted: list[str] = []
        if topic_id is not None:
            topic, _ = knowledge.topic(topic_id, strict=False)
            wanted = [ref.id for ref in topic.quantities]
        configs = [knowledge.config(entry.id) for entry in knowledge.configs()]
        runs = knowledge.runs()
    rows = [
        _config_row(
            config,
            [run for run in runs if run.config == config.id],
            wanted,
            knowledge,
            workdir,
        )
        for config in configs
    ]
    return sorted(
        rows,
        key=lambda row: (
            len(row["missing"]),
            _STATUS_ORDER.index(row["status"]),
            row["id"],
        ),
    )


@effects.tool(toolset, touches=frozenset())
async def list_carriers(
    ctx: RunContext[TurnDeps],
) -> dict[CarrierBook, list[dict[str, str | bool]]]:
    """List every carrier, grouped by book, flagged when it covers this session's model.

    A carrier is a technology or demand the network can carry. `covered` says
    whether the session's model has a section for it. Open one with
    `get_carrier` for its levers and boundary ladder.
    """
    rows: dict[CarrierBook, list[dict[str, str | bool]]] = {
        b: [] for b in CARRIER_BOOKS
    }
    with family.model_facing():
        carriers = _handle(ctx.deps).carriers()
    for carrier in carriers:
        rows[carrier.book].append(
            {"id": carrier.id, "title": carrier.title, "covered": carrier.covered}
        )
    return rows


async def get_carrier_impl(
    deps: TurnDeps, carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """Return the body of `get_carrier`, shared with the bundle reviewer."""
    knowledge = _handle(deps)
    with family.model_facing():
        carrier, section = knowledge.carrier(carrier_id, book, strict=False)
    if section is None:
        return _uncovered(knowledge, carrier.text)
    return {"card": carrier.text}


@effects.tool(toolset, touches=frozenset())
async def get_carrier(
    ctx: RunContext[TurnDeps],
    carrier_id: str,
    book: CarrierBook | None = None,
) -> dict[str, Any]:
    """Fetch one carrier, as it applies to this session's model.

    `card` is the composed card: the concept, then the model's frontmatter and
    `##` prose. In the model's prose, read
    Approach, Mechanism and Not covered, then the frontmatter's levers and
    boundary ladder for that model. Never apply a carrier to a model it has no
    section for.

    Args:
        carrier_id: The carrier's id from `list_carriers`.
        book: The carrier book, only needed when an id exists in several.
    """
    return await get_carrier_impl(ctx.deps, carrier_id, book)


async def get_method_impl(deps: TurnDeps, method_id: str) -> dict[str, Any]:
    """Return the body of `get_method`, shared with the bundle reviewer."""
    knowledge = _handle(deps)
    with family.model_facing():
        method, section = knowledge.method(method_id, strict=False)
        script = knowledge.method_script(method_id)
    found: dict[str, Any] = {"card": method.text}
    if section is None:
        found = _uncovered(knowledge, method.text)
    if script is not None:
        found["script"] = {
            "path": f"{ANALYSIS_DIR}/{script.file}",
            "inputs": script.inputs,
            "quantities": list(script.quantities),
            "outputs": {name: list(cols) for name, cols in script.outputs.items()},
        }
    return found


@effects.tool(toolset, touches=frozenset())
async def get_method(ctx: RunContext[TurnDeps], method_id: str) -> dict[str, Any]:
    """Fetch one analysis method's spec, as it applies to this session's model.

    `card` is the composed card: the concept, then the model's frontmatter and
    `##` prose. In the model's prose, read
    What and Notes, then the frontmatter's execution, invalidates and success
    metric for that model.

    A method with a program of its own adds `script`: the `path` the program has
    once copied into the project, the `inputs` it reads (the topic's user-input
    key, then the setting it fills), the `quantities` whose tables it needs and
    the `outputs` it writes, each file with its columns.

    Args:
        method_id: The method's id from the topic card.
    """
    return await get_method_impl(ctx.deps, method_id)


@effects.tool(toolset, touches=frozenset())
async def get_quantity(ctx: RunContext[TurnDeps], quantity_id: str) -> dict[str, Any]:
    """Read one quantity a topic needs and how this session's model yields it.

    `quantity` is model-free: its unit, the columns of its table (after `run`,
    `weather_year`, `horizon`) and its definition. `recipe` is how the model's
    solved files yield it: `how`, the `code` of its function and the `caveats`
    to pass on with the numbers; `None` with a `note` when the model has none.

    Args:
        quantity_id: The quantity's id, as a topic or a config's `provides` names it.
    """
    knowledge = _handle(ctx.deps)
    with model_facing():
        quantity, recipe = knowledge.quantity(quantity_id)
    found: dict[str, Any] = {
        "quantity": quantity.model_dump(mode="json"),
        "recipe": None if recipe is None else recipe.model_dump(mode="json"),
    }
    if recipe is None:
        found["note"] = (
            f"{knowledge.model} has no recipe for this quantity."
            if knowledge.model
            else "No model is bound, so there is no recipe."
        )
    return found


@effects.tool(toolset, touches=frozenset())
async def get_data_quality(
    ctx: RunContext[TurnDeps], country: str, family: str | None = None
) -> dict[str, Any]:
    """Read how well the model's input data covers a country (two-letter ISO code).

    Without `family`: the grade of each dataset family and the datasets graded
    D (`absent`), each with its family and what is missing. With `family`: that
    family's grade and each of its datasets with grade and detail.

    A C is a borrowed number the model routinely runs on: never raise it on its
    own. Raise a D only when the question rests on that dataset, naming the
    dataset, not the family. Give no letter grades unless the user asks.

    Args:
        country: Two-letter ISO code.
        family: A family id from the result without it, to see its datasets.
    """
    knowledge = _need_model(ctx.deps, "data-quality scorecards")
    with model_facing():
        card = knowledge.data_quality(country)
    families = {
        name: entry if isinstance(entry, dict) else {}
        for name, entry in card.families.items()
    }
    datasets = {
        name: entry if isinstance(entry, dict) else {}
        for name, entry in card.datasets.items()
    }
    head = {"country": card.country, "name": card.name}
    if family is None:
        owner = {
            dataset: name
            for name, entry in families.items()
            for dataset in (entry.get("detail") or {})
        }
        return {
            **head,
            "families": {name: entry.get("grade") for name, entry in families.items()},
            "absent": [
                {
                    "dataset": dataset,
                    "family": owner.get(dataset),
                    "detail": entry.get("detail"),
                }
                for dataset, entry in datasets.items()
                if entry.get("grade") == "D"
            ],
        }
    if family not in families:
        msg = (
            f"{card.country} has no data-quality family {family!r}; "
            f"families: {', '.join(sorted(families))}."
        )
        raise ModelRetry(msg)
    members = families[family].get("detail") or {}
    return {
        **head,
        "family": family,
        "grade": families[family].get("grade"),
        "datasets": [
            {
                "dataset": dataset,
                "grade": datasets.get(dataset, {}).get("grade", grade),
                "detail": datasets.get(dataset, {}).get("detail"),
            }
            for dataset, grade in members.items()
        ],
    }


@effects.tool(toolset, touches=frozenset())
async def get_input_figures(
    ctx: RunContext[TurnDeps], run: str
) -> list[dict[str, Any]] | dict[str, Any]:
    """List the input files of a run folder worth drawing, with queries.

    Read it before placing input figures on a run folder's Inputs board. Each
    row names a project-relative `path` already filled for the folder, what it
    `shows`, the `question` it answers and the chart `source`, `form` and `query`
    that draw it, `form` null for the source's default. A row with no file in the
    folder has `present` false; `describe_file` still confirms the names a file
    carries.

    Args:
        run: The run folder, as `run_folder` names it on a network or a run,
            for example `alpha-base`.
    """
    knowledge = _need_model(ctx.deps, "input figures")
    folder = PurePosixPath(run)
    if not folder.parts or folder.is_absolute() or ".." in folder.parts:
        msg = f"{run!r} is not a run folder; give a folder name inside the project."
        raise ModelRetry(msg)

    def fill(_db: Any, access: Any) -> list[FilledFile]:
        lister = functools.partial(file_names, access.project)
        return filled_files(RunFolderSubject(folder.as_posix(), knowledge, lister))

    try:
        rows = await calls.call(ctx.deps, fill, action="get_input_figures", write=False)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return [asdict(row) for row in rows]


@effects.tool(toolset, touches=frozenset())
async def list_models(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List every model in the registry with its description and coverage.

    Each row carries the model's id, name, status, card fields (scope,
    resolution, sectors, license, repository), its pinned ref, how many cards
    and country scorecards it has, and `default`, whether it is the model a new
    project falls back to. Use it when the user asks which models exist or
    which one fits.
    """
    with family.model_facing():
        listing = model_listing(Registry.open(_handle(ctx.deps).root))
    return [
        {**model.model_dump(mode="json"), "default": model.id == listing.default_model}
        for model in listing.models
    ]
