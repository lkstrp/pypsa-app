"""The turn helpers around a PydanticAI run: failure text, history and deps."""

import dataclasses
import logging

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from pypsa_app.backend.agent.deps import Exec, TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.turn import (
    HistoryEntry,
    RecordedEntry,
    TextEntry,
)
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from runner.calls import CallSurface

logger = logging.getLogger(__name__)


RATE_LIMITED = "The assistant is temporarily rate-limited. Please try again later."
GENERIC_FAILURE = "The assistant ran into an error. Please try again."
MESSAGE_CAP = 500
HTTP_TOO_MANY_REQUESTS = 429


def failure_message(e: Exception) -> str:
    """Return the user-facing sentence for a failed turn.

    Built where the cause is known.
    """
    logger.error("Turn failed", exc_info=e)
    if not isinstance(e, ModelHTTPError):
        return GENERIC_FAILURE
    if e.status_code == HTTP_TOO_MANY_REQUESTS:
        return RATE_LIMITED
    if isinstance(e.body, dict):
        err = e.body.get("error")
        fields = err if isinstance(err, dict) else e.body
        said = [
            text.strip()
            for text in (fields.get("message"), fields.get("detail"))
            if isinstance(text, str) and text.strip()
        ]
        if said:
            return ": ".join(said)[:MESSAGE_CAP]
    return f"The model provider refused the request (HTTP {e.status_code})."


def to_history(entries: list[HistoryEntry]) -> list[ModelMessage]:
    """Return the model messages a request's history entries replay as."""
    history: list[ModelMessage] = []
    for entry in entries:
        if isinstance(entry, TextEntry):
            if entry.role == "user":
                history.append(
                    ModelRequest(parts=[UserPromptPart(content=entry.content)])
                )
            else:
                history.append(ModelResponse(parts=[TextPart(content=entry.content)]))
        elif isinstance(entry, RecordedEntry):
            history.extend(ModelMessagesTypeAdapter.validate_python(entry.messages))
        else:
            preamble = TREE.render("compacted-history", summary=entry.content)
            history.append(ModelRequest(parts=[UserPromptPart(content=preamble)]))
    return history


def strip_instructions(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Return the messages with every request's `instructions` cleared."""
    return [
        dataclasses.replace(message, instructions=None)
        if isinstance(message, ModelRequest)
        else message
        for message in messages
    ]


def _loaded_skills(turn: TurnInput) -> set[str]:
    """Return the turn's skills the tree still carries, warning on each dropped one."""
    skills = set()
    for name in turn.skills:
        if name in TREE.skill_names:
            skills.add(name)
            continue
        logger.warning(
            "Unknown skill, dropped",
            extra={"session_id": str(turn.session_id), "skill": name},
        )
    return skills


def turn_deps(
    turn: TurnInput,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> TurnDeps:
    """Return the `TurnDeps` a turn runs with."""
    skills = _loaded_skills(turn)
    surface = exec.for_turn() if exec is not None else None
    return TurnDeps(
        user_id=turn.user_id,
        project_id=turn.project_id,
        session_id=turn.session_id,
        message_id=turn.message_id,
        step_id=turn.step_id,
        project=turn.project,
        model=turn.model,
        exec=(
            Exec(config=turn.exec, executor=surface.executor, envs=surface.envs)
            if turn.exec is not None and surface is not None
            else None
        ),
        skills=skills,
        knowledge=turn.knowledge,
        policy=turn.policy,
        monitors=turn.monitors,
        backends=turn.backends,
        local_mode=turn.local_mode,
        feedback_enabled=turn.feedback_enabled,
        focused_report_id=turn.view.focused_report_id,
        view_line=turn.view.line,
        stage=turn.view.stage,
        focused_pane=turn.view.focused_pane,
    )
