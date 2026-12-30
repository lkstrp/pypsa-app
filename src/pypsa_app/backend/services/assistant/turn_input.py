"""The turn's input, assembled from its assistant message row alone.

``build_turn_input`` is what the worker calls once it claims a turn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import JsonValue, TypeAdapter, ValidationError

from knowledge import Knowledge, Policy, registry_root
from pypsa_app.backend.errors import (
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import AgentMessage, AgentSession, Project
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    MessageContext,
    MessagePart,
)
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    HistoryEntry,
    Leftovers,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    TitlePlan,
)
from pypsa_app.backend.services.assistant.exec_view import (
    backends_payload,
    exec_payload,
)
from pypsa_app.backend.services.assistant.graph import (
    chat_engine,
    chat_graph,
    is_study_node,
)
from pypsa_app.backend.services.assistant.graph_store import MessageThreads
from pypsa_app.backend.services.assistant.history import build_history
from pypsa_app.backend.services.assistant.resume import monitor_context
from pypsa_app.backend.services.assistant.stage import TurnView, describe_stage
from pypsa_app.backend.services.assistant.titles import title_plan
from pypsa_app.backend.services.assistant.versions import prompt_text, text_of
from pypsa_app.backend.services.assistant.walk import try_step_walk
from pypsa_app.backend.services.llm import (
    allowed_models,
    node_model,
    resolve_connection,
)
from pypsa_app.backend.services.projects.project import WorkflowPin, current_workflow
from pypsa_app.backend.services.study.facts import change_path
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.specs import specs_block
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.folders import inside_repository
from pypsa_app.backend.workdir.paths import (
    folder_present,
    has_source,
    is_checkout,
    no_source_detail,
    project_dir,
)
from pypsa_app.backend.workflows.profile import knowledge_for, profile_for_project

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

    from contextgraph import Graph
    from pypsa_app.backend.observability.telemetry import StepWalk


@dataclass(frozen=True)
class TurnInput:
    """Everything a turn runs on, assembled from its message row alone.

    Carries no token and no app URL: the worker runs the turn in process with
    the turn's own ``Access``.
    """

    session_id: uuid.UUID
    message_id: uuid.UUID
    step_id: str
    node_id: str
    received: dict[str, JsonValue]
    received_note: str | None
    user_id: uuid.UUID
    project_id: uuid.UUID
    prompt: str
    history: list[HistoryEntry]
    monitors: MonitorContext
    model: ModelConfig
    exec: ExecConfig | None
    project: ProjectDirInfo
    knowledge: Knowledge | None
    policy: Policy | None
    backends: list[BackendInfo]
    local_mode: bool
    feedback_enabled: bool
    timeout: float
    title: TitlePlan | None
    # The parts already on the row (resume chips), seeding the sink.
    parts: tuple[MessagePart, ...]
    view: TurnView
    prompt_kind: Literal["user", "answers", "event"] = "user"
    answers: list[dict[str, Any]] = field(default_factory=list)
    # The composer text sent with the answers, the prompt renders it in prose.
    own_words: str = ""
    # Where the turn starts in the walk, None with tracing off.
    walk: StepWalk | None = None


def _prompt_kind_and_answers(
    prompt_row: AgentMessage | None,
) -> tuple[Literal["user", "answers", "event"], list[dict[str, Any]]]:
    """Classify the prompt row: event, answer parts, or a plain user prompt."""
    if prompt_row is None:
        return "user", []
    if prompt_row.role == "event":
        return "event", []
    answers = [
        {k: v for k, v in part.items() if k != "type"}
        for part in (prompt_row.parts or {}).get("parts", [])
        if part.get("type") == "answer"
    ]
    return ("answers", answers) if answers else ("user", [])


def node_model_config(
    db: Session,
    node_id: str,
    overrides: Mapping[str, str],
    graph: Graph | None = None,
) -> ModelConfig:
    """Return the model `node_id` runs on, from the instance-wide assistant connection.

    `graph` defaults to the chat graph, tests pass their own.
    """
    connection = resolve_connection(db)
    allowed = allowed_models(db)
    if connection is None or not allowed:
        msg = "No assistant model is configured. Ask an admin to enable one."
        raise UnavailableError(msg)
    model = node_model(
        (graph or chat_graph()).node(node_id),
        overrides,
        settings.agent.model_tiers,
        allowed,
    )
    return ModelConfig(
        model=model, api_key=connection.api_key, base_url=connection.base_url
    )


def _view(
    db: Session, project_id: uuid.UUID, prompt_row: AgentMessage | None
) -> TurnView:
    """Return the prompt's stored context as the turn's view of the stage."""
    if prompt_row is None or not prompt_row.context:
        return TurnView()
    try:
        context = MessageContext.model_validate(prompt_row.context)
    except ValidationError as e:
        # A prompt saved before the stage context took its current shape.
        msg = "This prompt's stage context is out of date. Send it again."
        raise UnprocessableError(msg) from e
    return describe_stage(db, project_id, context)


_HISTORY = TypeAdapter(list[HistoryEntry])


def _folder_kind(
    project: Project | None, workflow: WorkflowPin | None
) -> Literal["checkout", "plain", "empty"]:
    if project is None or workflow is None:
        return "empty"
    if project.path is not None:
        # From the pin, so the kind and the commit come from one read of git.
        return "checkout" if workflow.sha is not None else "plain"
    return "checkout" if has_source(project) else "empty"


def _below_a_repository(project: Project) -> bool:
    """Whether a folder without a repository of its own lies inside one."""
    root = project_dir(project)
    return not is_checkout(root, follow_gitfile=True) and inside_repository(root)


def build_turn_input(
    db: Session, message: AgentMessage, networks: list[dict[str, str]]
) -> TurnInput:
    """Assemble the input of the turn ``message`` opens.

    Any pending monitor wake is folded into its prompt, so the caller commits.
    """
    session = db.get(AgentSession, message.session_id)
    if session is None:
        msg = "Session not found"
        raise NotFoundError(msg)
    project = db.get(Project, session.project_id)
    assert message.prompt_id is not None, "a queued turn always has a prompt"  # noqa: S101
    prompt_row = db.get(AgentMessage, message.prompt_id)
    # Read once, so the turn keeps the commit it began with.
    workflow = current_workflow(project) if project is not None else None
    # Only the checkout-facing fields below wait for the filled source.
    workflow_url = (
        workflow.url
        if project is not None and workflow is not None and folder_present(project)
        else None
    )
    folder_kind = _folder_kind(project, workflow)
    profile = profile_for_project(project) if project is not None else None
    exec_config = exec_payload()
    study = open_study_of(db, session.id)
    step_id = message.step_id
    walked = chat_engine(db).open(str(session.id))
    step = walked.step(step_id)
    node_id = step.node_id
    prompt_kind, answers = _prompt_kind_and_answers(prompt_row)
    return TurnInput(
        session_id=session.id,
        message_id=message.id,
        step_id=step_id,
        node_id=node_id,
        received=dict(step.received.fields),
        received_note=step.received.note,
        user_id=session.user_id,
        project_id=session.project_id,
        prompt=prompt_text(prompt_row) if prompt_row is not None else "",
        history=_HISTORY.validate_python(
            build_history(MessageThreads(db).rows(str(session.id), step_id))
        ),
        monitors=MonitorContext.model_validate(
            monitor_context(db, session, delivered_message_id=message.prompt_id)
        ),
        model=node_model_config(db, node_id, session.model_overrides),
        exec=ExecConfig.model_validate(exec_config) if exec_config else None,
        project=ProjectDirInfo.model_validate(
            {
                "project_id": str(session.project_id),
                "folder_kind": folder_kind,
                "inside_repository": (
                    project is not None
                    and folder_kind == "plain"
                    and _below_a_repository(project)
                ),
                "workflow_url": workflow_url,
                "model_id": project.model_id if project is not None else None,
                "source_state": (
                    project.source_state.value
                    if project is not None and project.source_state is not None
                    else None
                ),
                "workflow_sha": workflow.sha if workflow is not None else None,
                "no_source": (
                    no_source_detail(project)
                    if project is not None and not has_source(project)
                    else None
                ),
                "workdir": str(project_dir(project)) if project is not None else "",
                "networks": networks,
                # A study step's first turn runs before any write opens the row.
                "specs_block": (
                    specs_block((study.specs if study else None) or {}, profile)
                    if study is not None or is_study_node(node_id)
                    else None
                ),
                "change_path": change_path() if node_id == "study_scope" else None,
                "leftovers": (
                    Leftovers(paths=study.leftover_edits)
                    if study is not None and node_id == "study_change"
                    else None
                ),
            }
        ),
        knowledge=knowledge_for(project.model_id if project is not None else None),
        policy=Policy.open(registry_root()),
        backends=[
            BackendInfo.model_validate(b) for b in backends_payload(db, session.user_id)
        ],
        local_mode=settings.backends_editable,
        feedback_enabled=settings.feedback_enabled,
        timeout=float(settings.agent.turn_timeout),
        title=title_plan(db, session),
        parts=tuple(AgentMessageParts.model_validate(message.parts or {}).parts),
        view=_view(db, session.project_id, prompt_row),
        prompt_kind=prompt_kind,
        answers=answers,
        own_words=text_of(prompt_row)
        if prompt_row is not None and prompt_kind == "answers"
        else "",
        walk=(
            try_step_walk(db, walked, chat_graph(), step_id)
            if telemetry.enabled()
            else None
        ),
    )


__all__ = ["TurnInput", "TurnView", "build_turn_input", "node_model_config"]
