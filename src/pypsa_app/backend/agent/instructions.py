"""The assistant's instruction composers, ordered by `primary.SHARED_INSTRUCTIONS`."""

import json
from pathlib import Path

from pydantic_ai import RunContext

from contextgraph.nodes import handle_fields
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.turn_types import BackendInfo

_NETWORKS_SHOWN = 20


def _backends_notice(backends: list[BackendInfo]) -> str:
    """Return the user's backends as a list, the default one marked."""
    default = next((b for b in backends if b.default), None)
    fallback = (
        TREE.render("backends-default", name=default.name)
        if default is not None
        else TREE.render("backends-no-default")
    )
    lines = "\n".join(
        f"- {b.name} ({b.type}{', default' if b.default else ''})" for b in backends
    )
    return TREE.render("backends", fallback=fallback, list=lines)


def writing_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Return how a chat reply is written, the same text on every interactive node."""
    del ctx
    return TREE.render("writing")


def _checkout_phrase(deps: TurnDeps) -> str:
    model_id = deps.project.model_id
    commit = deps.project.workflow_sha
    if deps.project.folder_kind != "empty":
        if deps.project.source_state == "unfilled" and model_id and commit:
            return TREE.render("template-source", model=model_id, commit=commit)
        bound = deps.project.source_state is not None
        source = deps.project.workflow_url or (model_id if bound else None)
        if source:
            return TREE.render("checkout", workflow=source, model=model_id or source)
        if commit is not None:
            return TREE.render("checkout-no-origin", commit=commit)
    return TREE.render("no-checkout")


def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree."""
    deps = ctx.deps
    root = str(Path(deps.project.workdir))
    model_id = deps.project.model_id
    if deps.project.folder_kind == "plain":
        inside = ""
        if deps.project.inside_repository:
            inside = f" {TREE.render('inside-repository')}"
        text = TREE.render("plain-folder", root=root, inside=inside)
    else:
        text = TREE.render("project", root=root, checkout=_checkout_phrase(deps))
    if deps.project.no_source is not None:
        text = f"{text}\n\n{TREE.render('no-source', detail=deps.project.no_source)}"
    elif model_id is None:
        text = f"{text}\n\n{TREE.render('unprofiled')}"
    return text


def received_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return what the step received when it was entered, None when nothing came.

    A null field is left out: the handover's model dump carries every default. So
    is a handle field, which only code passes on.
    """
    deps = ctx.deps
    parts: list[str] = []
    graph = chat_graph()
    handles = (
        handle_fields(graph.node(deps.node_id).accepts)
        if deps.node_id in graph.ids
        else {}
    )
    received = {
        k: v
        for k, v in (deps.received or {}).items()
        if v is not None and k not in handles
    }
    if received:
        parts.append(json.dumps(received, indent=2))
    if deps.received_note:
        parts.append(deps.received_note)
    if not parts:
        return None
    return TREE.render("received", received="\n\n".join(parts))


def backends_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the backends notice, when the user has more than one backend."""
    if len(ctx.deps.backends) <= 1:
        return None
    return _backends_notice(ctx.deps.backends)


def model_context_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the bound model's context fragments, in file-name order."""
    knowledge = ctx.deps.knowledge
    if knowledge is None:
        return None
    fragments = [text.strip() for text in knowledge.context()]
    return "\n\n".join(fragments) if fragments else None


def monitor_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Tell the model what it is watching and what settled since its last turn."""
    monitors = ctx.deps.monitors
    if monitors is None:
        return None
    lines: list[str] = []
    if monitors.armed:
        lines.append(TREE.render("armed-monitors"))
        lines += [
            f"- run {m.name}, id {m.subject_id}, monitor {m.id}, "
            f"armed {m.started_at}, deadline {m.deadline or 'none'}"
            for m in monitors.armed
        ]
    if monitors.notes:
        lines.append(TREE.render("since-last-turn"))
        lines += [f"- {note}" for note in monitors.notes]
    return "\n".join(lines) or None


def networks_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the networks the turn started with and their states, a few by name."""
    # Ready ones first, so the cap never hides them behind steps in between.
    listed = sorted(ctx.deps.project.networks, key=lambda n: n.state != "ready")
    if not listed:
        return None
    # A file name may hold newlines, which must not start a line of their own.
    lines = [
        f"- {json.dumps(n.path, ensure_ascii=False)[1:-1]} ({n.state})"
        for n in listed[:_NETWORKS_SHOWN]
    ]
    if len(listed) > _NETWORKS_SHOWN:
        lines.append(f"- {len(listed) - _NETWORKS_SHOWN} more in `list_networks`")
    return TREE.render("turn-networks", list="\n".join(lines))


def view_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return what the user has on screen, when the message carried any."""
    if ctx.deps.view_line is None:
        return None
    return TREE.render("view", line=ctx.deps.view_line)
