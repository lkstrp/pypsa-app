"""OpenTelemetry tracing for assistant turns, gated on the telemetry level.

It sits below the services, which emit spans too and cannot import `agent`.

One process-wide, decide-once tracer provider owns a batch processor and the
OTLP/HTTP protobuf exporter, and turns on pydantic-ai's built-in
instrumentation. `turn_events` opens one `turn` span per assistant reply,
carrying the session and message id, so the agent, model request and tool
spans hang beneath it.

`PYPSA_APP_INFRA_TELEMETRY_LEVEL` decides what leaves: `off` (the default) builds
nothing whatever the endpoint or an injected exporter say, `metadata` exports span
names, timings, token counts, tool names and salted user and project hashes
but no content, `content` also exports prompts, tool arguments and results.
Unless `off`, the gate is the standard `OTEL_EXPORTER_OTLP_ENDPOINT` (or
the traces-specific `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`): unset or empty means
nothing is configured, no provider is built and no span exists. The global
OpenTelemetry tracer provider is never touched; pydantic-ai and the turn span
receive this provider explicitly. The SDK's own atexit hook flushes the batch on process
exit, so a local-mode CLI run loses nothing.

`TURN_SPAN_NAME` and the two attribute keys are the contract tools/console
ingests against: the turn span is the one named `turn`, its session and message
id denormalized onto it, with the user and project hashes alongside.

Turn and `node:<id>` spans also carry a `StepWalk`, the session's place in its
context graph. Its payload fields leave at `content` only.
"""

import contextlib
import json
import logging
import os
import uuid
from collections.abc import Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Literal

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Span, Status, StatusCode
from pydantic import JsonValue
from pydantic_ai import Agent
from pydantic_ai.agent import InstrumentationSettings

from pypsa_app.backend.observability.pseudonym import DEFAULT_SERVICE_NAME, hash_id
from pypsa_app.backend.settings import settings

TURN_SPAN_NAME = "turn"
ATTR_SESSION_ID = "pypsa_app.session_id"
ATTR_MESSAGE_ID = "pypsa_app.message_id"
ATTR_ROLE = "pypsa_app.role"
ATTR_USER_HASH = "pypsa_app.user_hash"
ATTR_PROJECT_HASH = "pypsa_app.project_hash"
ATTR_PROMPT_KIND = "pypsa_app.prompt_kind"
ATTR_ANSWERS = "pypsa_app.answers"
ATTR_OWN_WORDS = "pypsa_app.own_words"
ATTR_FAILURE_KIND = "pypsa_app.failure_kind"
ATTR_NODE_ID = "pypsa_app.node_id"
ATTR_STEP_ID = "pypsa_app.step_id"
ATTR_BRANCH_ID = "pypsa_app.branch_id"
ATTR_STEP_VIA = "pypsa_app.step_via"
ATTR_STEP_FROM = "pypsa_app.step_from"
ATTR_STEP_STATUS = "pypsa_app.step_status"
ATTR_GRAPH_HASH = "pypsa_app.graph_hash"
ATTR_FACT_PREFIX = "pypsa_app.fact."
ATTR_BLOCKING = "pypsa_app.blocking"
ATTR_OUTCOME = "pypsa_app.outcome"
ATTR_RECEIVED = "pypsa_app.received"
ATTR_RECEIVED_NOTE = "pypsa_app.received_note"
ATTR_REPORT = "pypsa_app.report"
ATTR_REPORT_NOTE = "pypsa_app.report_note"
ATTR_VALUES = "pypsa_app.values"
TRACER_NAME = "pypsa_app.agent"

logger = logging.getLogger(__name__)

Level = Literal["off", "metadata", "content"]


class _State:
    """Process-wide, decide-once singleton.

    It is held on one instance so the module functions mutate its fields
    instead of rebinding module globals.

    `decided` records that the environment has been read; `provider` is the
    result (``None`` means tracing is off); `level` is the level it was
    decided at.
    """

    decided: bool = False
    provider: TracerProvider | None = None
    level: Level = "off"


_state = _State()


def _endpoint_set() -> bool:
    """Whether the standard OTLP endpoint env var (either form) is non-empty."""
    return bool(
        os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    )


def configure(
    exporter: SpanExporter | None = None, level: Level | None = None
) -> TracerProvider | None:
    """Decide once whether to trace, then always return that decision.

    The first call reads the environment (or takes an injected exporter as the
    test seam) and builds the provider; every later call returns the same
    result without re-reading anything. `level` defaults to the setting. At
    `off` nothing is built and `None` is remembered, whatever the endpoint or
    an injected exporter say. With no exporter and no OTLP endpoint set,
    tracing is off too.
    """
    if _state.decided:
        return _state.provider
    if level is None:
        level = settings.infra.telemetry_level
    if level == "off":
        _state.decided = True
        _state.provider = None
        _state.level = "off"
        return None
    if exporter is None:
        if not _endpoint_set():
            _state.decided = True
            _state.provider = None
            _state.level = "off"
            return None
        # With no args the exporter reads the endpoint env var itself.
        exporter = OTLPSpanExporter()
    service_name = os.environ.get("OTEL_SERVICE_NAME") or DEFAULT_SERVICE_NAME
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    content = level == "content"
    Agent.instrument_all(
        InstrumentationSettings(
            tracer_provider=provider,
            include_content=content,
            include_binary_content=content,
            include_model_request_parameters=content,
        )
    )
    # Record the decision only once it is durable: if building the provider
    # raised (a misconfigured exporter env), the next turn retries and fails
    # loudly instead of silently running untraced for the process lifetime.
    _state.provider = provider
    _state.level = level
    _state.decided = True
    return provider


def enabled() -> bool:
    """Whether spans are exported, False too if the provider cannot be built."""
    try:
        return configure() is not None
    except Exception:
        logger.warning("Telemetry could not be configured", exc_info=True)
        return False


@dataclass(frozen=True)
class StepWalk:
    """One step of a session's walk through the context graph, as a span tells it."""

    session_id: str
    node_id: str
    step_id: str
    branch_id: str
    via: str
    entered_from: str | None
    status: str
    graph_hash: str
    facts: dict[str, JsonValue]
    blocking: bool | None
    outcome: str | None
    received: dict[str, JsonValue]
    received_note: str | None
    report: dict[str, JsonValue] | None
    report_note: str | None
    values: dict[str, JsonValue]


def _compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def _walk_attributes(walk: StepWalk) -> dict[str, str | bool | int | float]:
    """Attributes of `walk` allowed at the decided level, Nones left out."""
    attributes: dict[str, Any] = {
        ATTR_NODE_ID: walk.node_id,
        ATTR_STEP_ID: walk.step_id,
        ATTR_BRANCH_ID: walk.branch_id,
        ATTR_STEP_VIA: walk.via,
        ATTR_STEP_FROM: walk.entered_from,
        ATTR_STEP_STATUS: walk.status,
        ATTR_GRAPH_HASH: walk.graph_hash,
        ATTR_BLOCKING: walk.blocking,
        ATTR_OUTCOME: walk.outcome,
    }
    for name, fact in walk.facts.items():
        scalar = fact is None or isinstance(fact, str | int | float)
        attributes[ATTR_FACT_PREFIX + name] = fact if scalar else _compact(fact)
    if _state.level == "content":
        attributes[ATTR_RECEIVED] = _compact(walk.received)
        attributes[ATTR_RECEIVED_NOTE] = walk.received_note
        attributes[ATTR_REPORT] = None if walk.report is None else _compact(walk.report)
        attributes[ATTR_REPORT_NOTE] = walk.report_note
        attributes[ATTR_VALUES] = _compact(walk.values)
    return {key: value for key, value in attributes.items() if value is not None}


def set_walk(span: Span, walk: StepWalk) -> None:
    """Put `walk` on an open span, again once its status or outcome is known."""
    if _state.provider is not None:
        span.set_attributes(_walk_attributes(walk))


def turn_span(  # noqa: PLR0913 -- each is one fact of the span
    session_id: str,
    message_id: str,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    *,
    prompt_kind: str,
    answers: list[dict[str, Any]],
    own_words: str,
    walk: StepWalk | None = None,
) -> AbstractContextManager[Span]:
    """Return the per-turn parent span, or a no-op when tracing is off.

    Unconfigured, this is `nullcontext(INVALID_SPAN)`, whose `record_exception`
    and `set_status` are no-ops, so the turn loop needs no configured/off
    branch. Configured, it starts and makes current the `turn` span carrying
    the raw session and message ids (random UUIDs the console joins on) and
    the salted user and project hashes, and at level `content` the prompt kind,
    the answers JSON and the user's own words beside the answers.
    """
    if _state.provider is None:
        return contextlib.nullcontext(trace.INVALID_SPAN)
    tracer = _state.provider.get_tracer(TRACER_NAME)
    attributes: dict[str, str | bool | int | float] = {
        ATTR_SESSION_ID: session_id,
        ATTR_MESSAGE_ID: message_id,
        ATTR_ROLE: "chat",
        ATTR_USER_HASH: hash_id(user_id),
        ATTR_PROJECT_HASH: hash_id(project_id),
    }
    if _state.level == "content":
        attributes[ATTR_PROMPT_KIND] = prompt_kind
        attributes[ATTR_ANSWERS] = json.dumps(answers, separators=(",", ":"))
        attributes[ATTR_OWN_WORDS] = own_words
    if walk is not None:
        attributes |= _walk_attributes(walk)
    return tracer.start_as_current_span(TURN_SPAN_NAME, attributes=attributes)


@contextlib.contextmanager
def _span(
    name: str, attributes: dict[str, str | bool | int | float]
) -> Generator[Span]:
    """Start a current span, or a no-op when tracing is off.

    A failure escaping the block goes through `record_error`, so below `content`
    no message leaves.
    """
    if _state.provider is None:
        yield trace.INVALID_SPAN
        return
    tracer = _state.provider.get_tracer(TRACER_NAME)
    with tracer.start_as_current_span(
        name,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            record_error(span, exc)
            raise


def role_span(role: str) -> AbstractContextManager[Span]:
    """Return a span for one non-turn model call tagged with its role, or a no-op."""
    return _span(role, {ATTR_ROLE: role})


def node_span(walk: StepWalk) -> AbstractContextManager[Span]:
    """Return the span of a node's work outside a turn, or a no-op."""
    role = f"node:{walk.node_id}"
    return _span(
        role,
        {ATTR_ROLE: role, ATTR_SESSION_ID: walk.session_id} | _walk_attributes(walk),
    )


def emit_node(walk: StepWalk) -> None:
    """Export a node span with no duration, for a step no work of ours covers."""
    with node_span(walk):
        pass


def record_error(span: Span, exc: BaseException) -> None:
    """Mark the turn span failed, recording the exception only at `content`."""
    if _state.level == "content":
        span.record_exception(exc)
        span.set_status(StatusCode.ERROR)
        return
    span.set_status(StatusCode.ERROR)
    span.add_event("exception", {"exception.type": type(exc).__qualname__})


def record_budget_stop(span: Span, message: str) -> None:
    """Mark the turn span failed by a budget the runner caught inside the run.

    `message` is the runner's own text, never user content, so it goes out at
    every level, named after pydantic-ai's exception as a raised one would be.
    The failure kind attribute is what a reader matches on, not the message.
    """
    span.set_status(Status(StatusCode.ERROR, f"UsageLimitExceeded: {message}"))
    span.set_attribute(ATTR_FAILURE_KIND, "budget")


def reset() -> None:
    """Tear the singleton down and forget the decision (tests only).

    Turns pydantic-ai instrumentation off, shuts any provider down (flushing
    its batch), and forgets the decision so the next `configure()` decides
    again against the current environment.
    """
    Agent.instrument_all(False)  # noqa: FBT003 pydantic-ai's off switch is a bool
    if _state.provider is not None:
        _state.provider.shutdown()
    _state.provider = None
    _state.level = "off"
    _state.decided = False
