"""Generate the console's span fixtures from the app's own telemetry.

Run as ``uv run python -m tests.support.console_spans [fixture ...]``, every
fixture when none is named.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import sys
import uuid
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest import mock

from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.id_generator import IdGenerator
from pydantic import TypeAdapter
from pydantic_ai import Agent, ModelRetry
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import UsageLimits

from contextgraph import Engine, InMemoryStore, WaitFor
from pypsa_app.backend.agent import ask_tools, calls
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartLint,
    ChartRenderResponse,
    Encoding,
    TableData,
)
from pypsa_app.backend.schemas.directive import (
    cite_directive,
    definition_payload,
)
from pypsa_app.backend.services.assistant import graph
from pypsa_app.backend.services.assistant.graph_definition import describe_graph
from pypsa_app.backend.services.assistant.job_runner import JobRunner
from pypsa_app.backend.services.assistant.results import AgentDocument
from pypsa_app.backend.services.assistant.versions import render_answers
from pypsa_app.backend.services.assistant.walk import step_walk
from pypsa_app.backend.services.charts.sample import row_sample
from pypsa_app.backend.services.study import asks

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from contextgraph import Session as GraphSession

ROOT = Path(__file__).resolve().parents[2]
CONSOLE = ROOT / "tools" / "console"
FIXTURES = CONSOLE / "tests" / "fixtures"

SESSION_ID = "5e5510a0-0000-4000-8000-000000000001"
REPORT_SESSION_ID = "5e5510a0-0000-4000-8000-000000000002"
METADATA_SESSION_ID = "5e5510a0-0000-4000-8000-000000000003"
WALK_SESSION_ID = "5e5510a0-0000-4000-8000-000000000004"
WALK_METADATA_SESSION_ID = "5e5510a0-0000-4000-8000-000000000005"
_WALK_EPOCH_NS = 1_800_000_000_000_000_000
_WALK_TICK_NS = 1_000_000_000
USER_ID = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
PROJECT_ID = uuid.UUID("00000000-0000-4000-8000-0000000000b1")
SERVICE_NAME = "dev"
INSTANCE_ID = "00000000-0000-4000-8000-0000000000c1"
TOOL_CALL_LIMIT = 3
REPORT_ID = uuid.UUID("c0de0000-0000-4000-8000-000000000001")
CHART_ID = uuid.UUID("c0de0000-0000-4000-8000-000000000002")
INSTRUCTIONS = "You are the PyPSA assistant. Be terse."
CHART_DEFINITION = {
    "source": "statistics",
    "form": "bar",
    "query": {"metric": "optimal_capacity"},
    "networks": ["networks/de-2030.nc"],
}

# (turn name -> fixed message id)
MESSAGE_IDS = {
    name: f"3e550000-0000-4000-8000-{index:012d}"
    for index, name in enumerate(
        [
            "ask",
            "answers",
            "settle",
            "event",
            "chart",
            "delegate",
            "submit",
            "budget",
            "report",
            "diagnose",
            "enter_scope",
            "scope",
            "enter_bundle",
            "bundle",
            "resume",
            "rescope",
        ],
        start=1,
    )
}

# pydantic-ai stamps these with time-based uuids, counters keep reruns stable.
_RANDOM_ID_ATTRS = ("gen_ai.agent.call.id", "gen_ai.conversation.id")

Steps = list[list[Any]]


class _CountingIds(IdGenerator):
    """Sequential trace and span ids, shared by both levels and stable across runs."""

    def __init__(self, start: int = 1) -> None:
        self._traces = itertools.count(start)
        self._spans = itertools.count(start)

    def generate_span_id(self) -> int:
        return next(self._spans)

    def generate_trace_id(self) -> int:
        return next(self._traces) << 64


def _call(name: str, args: dict[str, Any], call_id: str) -> ToolCallPart:
    return ToolCallPart(tool_name=name, args=args, tool_call_id=call_id)


def _scripted(steps: Steps) -> FunctionModel:
    """A model that answers its n-th request with the n-th list of parts."""
    index = itertools.count()

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=steps[next(index)])

    return FunctionModel(fn, model_name="scripted")


def _questions() -> list[dict[str, Any]]:
    return [
        {
            "kind": "choice",
            "key": "scope",
            "question": "Which region should the study cover?",
            "options": [
                {"value": "de", "label": "Germany", "default": True},
                {"value": "eu", "label": "Europe", "detail": "Slower to solve"},
            ],
        },
        {
            "kind": "choice",
            "key": "resolution",
            "question": "Which time resolution?",
            "options": [
                {"value": "1h", "label": "Hourly"},
                {"value": "3h", "label": "3-hourly", "default": True},
            ],
            "multiple": True,
        },
    ]


def _report_saved(name: str, markdown: str = "", version: int = 1) -> dict[str, Any]:
    """What `create_report` and `save_document` return in the app."""
    return AgentDocument(
        document_id=REPORT_ID,
        kind="report",
        name=name,
        slug=name.lower(),
        address=f"report:{REPORT_ID}@{version}",
        version=version,
        body={"markdown": markdown},
    ).model_dump(mode="json", exclude_none=True)


def _chart_result(definition: dict[str, Any]) -> dict[str, Any]:
    """What `charts_tools.create_chart` returns, built from the app's own models."""
    chart: ChartDefinition = TypeAdapter(ChartDefinition).validate_python(definition)
    rows: list[list[str | float | None]] = [[f"gen{i}", 100.0 + i] for i in range(12)]
    rendered = ChartRenderResponse(
        definition=chart,
        data=TableData(
            columns=["carrier", "value"], rows=rows, encoding=Encoding(x="carrier")
        ),
        unit="MW",
        networks=[],
        title="Generation capacity",
        lint=ChartLint(
            x="carrier",
            series=None,
            series_count=0,
            points=len(rows),
            unit="MW",
            notes=[],
            facet=None,
            panels=1,
        ),
    )
    shown = rendered.model_dump(mode="json", include={"title", "lint"})
    shown["lint"]["sample"] = row_sample(rendered.data)
    return {
        **shown,
        "address": f"chart:{CHART_ID}@1",
        "directive": cite_directive(f"chart:{CHART_ID}"),
        "definition": definition_payload(chart),
        "project_id": str(PROJECT_ID),
    }


def _build_agent(state: dict[str, Any]) -> Agent[Any, Any]:
    """The assistant agent: the app's tool names and result shapes, stub bodies."""
    agent: Agent[Any, Any] = Agent(
        FunctionModel(lambda m, i: ModelResponse(parts=[]), model_name="unused"),
        name="agent",
        instructions=INSTRUCTIONS,
        output_type=[str, ask_tools.ASK_OUTPUT],
    )

    @agent.tool_plain
    def settle_spec(key: str, value: str) -> dict[str, Any]:
        """Settle one spec key."""
        if key == "carriers":
            return {"error": "carriers: unknown carrier 'fusion'"}
        return {"key": key, "value": value, "settled": True}

    @agent.tool_plain
    def write_bundle(name: str) -> dict[str, Any]:
        """Write the study bundle."""
        if not state.get("bundle_retried"):
            state["bundle_retried"] = True
            msg = "bundle is missing the solver options"
            raise ModelRetry(msg)
        return {"written": True, "name": name}

    @agent.tool_plain
    def submit_bundle() -> dict[str, Any]:
        """Submit the written bundle as a run."""
        return {"run_id": "7a110000-0000-4000-8000-000000000001", "name": "de-2030"}

    @agent.tool_plain
    def create_chart(definition: dict[str, Any]) -> dict[str, Any]:
        """Draw a chart."""
        return _chart_result(definition)

    @agent.tool_plain
    def create_report(name: str) -> dict[str, Any]:
        """Create an empty report."""
        return _report_saved(name)

    @agent.tool_plain
    def save_document(
        version: int, body: dict[str, Any], document: str
    ) -> dict[str, Any]:
        """Save a document's body."""
        return _report_saved("Capacity", body["markdown"], version + 1)

    @agent.tool_plain
    async def delegate(target: str, task: str) -> str:
        """Hand a task to a sub-agent."""
        sub = Agent(
            _scripted([[TextPart("Capacity looks plausible; **no** red flags.")]]),
            name=target,
        )
        with telemetry.role_span(f"node:{target}"):
            result = await sub.run(task)
        return result.output

    return agent


async def _no_profile(*_args: Any, **_kwargs: Any) -> None:
    return None


class _Session:
    """One scripted session: its turns share the agent and the message history."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.agent = _build_agent({})
        self.deps = SimpleNamespace(halt=None, skills=(), node_id=graph.CHAT)
        self.history: list[ModelMessage] = []

    async def turn(
        self,
        name: str,
        prompt: str,
        steps: Steps,
        *,
        kind: str = "user",
        answers: list[dict[str, Any]] | None = None,
        own_words: str = "",
        limits: UsageLimits | None = None,
    ) -> Any:
        with telemetry.turn_span(
            self.session_id,
            MESSAGE_IDS[name],
            USER_ID,
            PROJECT_ID,
            prompt_kind=kind,
            answers=answers or [],
            own_words=own_words,
        ) as span:
            # Driven like `ModelRunner.run`: the budget stop is caught inside the
            # run, so only the turn span carries it.
            async with self.agent.iter(
                prompt,
                deps=self.deps,
                model=_scripted(steps),
                message_history=self.history,
                usage_limits=limits,
            ) as run:
                try:
                    async for _node in run:
                        pass
                except UsageLimitExceeded:
                    limit = limits.tool_calls_limit if limits else None
                    telemetry.record_budget_stop(
                        span, f"Tool-call budget of {limit} exhausted for this turn"
                    )
                    return None
        result = run.result
        assert result is not None
        self.history = result.all_messages()
        return result


async def _run_session(session_id: str = SESSION_ID) -> None:
    """Run the scripted session under the already configured telemetry."""
    turn = _Session(session_id).turn
    result = await turn(
        "ask",
        "Set up a Germany 2030 study.",
        [
            [
                TextPart("Two quick questions before I settle the spec."),
                _call("ask", {"questions": _questions()}, "call_ask"),
            ]
        ],
    )
    asked = result.output.questions
    answer_parts = [
        {
            "question_id": asked[0].id,
            "key": "scope",
            "values": ["de"],
            "other": False,
        },
        {
            "question_id": asked[1].id,
            "key": "resolution",
            "values": ["1h", "every 2 hours"],
            "other": True,
        },
    ]
    own_words = "Use the 2013 weather year."
    await turn(
        "answers",
        render_answers(answer_parts, own_words),
        [[TextPart("Thanks. Scope is **Germany**, resolution every 2 hours.")]],
        kind="answers",
        answers=answer_parts,
        own_words=own_words,
    )
    keys = ["scope", "resolution", "carriers", "year", "solver"]
    await turn(
        "settle",
        "Settle the whole spec now.",
        [
            [
                _call("settle_spec", {"key": key, "value": "x"}, f"call_settle_{key}")
                for key in keys
            ],
            [TextPart("Settled four keys; `carriers` was rejected.")],
        ],
    )
    await turn(
        "event",
        "Monitor fired: clone of the workflow finished.",
        [[TextPart("The workflow is ready.")]],
        kind="event",
    )
    await turn(
        "chart",
        "Plot the installed capacity.",
        [
            [_call("create_chart", {"definition": CHART_DEFINITION}, "call_chart")],
            [TextPart("Coal and gas lead the installed capacity.")],
        ],
    )
    await turn(
        "delegate",
        "Have the analyst sanity-check the capacities.",
        [
            [
                _call(
                    "delegate",
                    {"target": "analyst", "task": "Check the capacities."},
                    "call_delegate",
                )
            ],
            [TextPart("The analyst found nothing wrong.")],
        ],
    )
    await turn(
        "submit",
        "Write the bundle and submit it.",
        [
            [_call("write_bundle", {"name": "de-2030"}, "call_write_1")],
            [_call("write_bundle", {"name": "de-2030"}, "call_write_2")],
            [_call("submit_bundle", {}, "call_submit")],
            [TextPart("Submitted run `de-2030`.")],
        ],
    )
    await turn(
        "budget",
        "Re-check every spec key once more.",
        [
            [_call("settle_spec", {"key": "a", "value": "x"}, "call_b1")],
            [_call("settle_spec", {"key": "b", "value": "x"}, "call_b2")],
            [_call("settle_spec", {"key": "c", "value": "x"}, "call_b3")],
            [_call("settle_spec", {"key": "d", "value": "x"}, "call_b4")],
            [TextPart("unreachable")],
        ],
        limits=UsageLimits(tool_calls_limit=TOOL_CALL_LIMIT),
    )


async def _run_report_session() -> None:
    """A second session that saves a report, the ending the main one never reaches."""
    await _Session(REPORT_SESSION_ID).turn(
        "report",
        "Write up the installed capacity in a report.",
        [
            [_call("create_report", {"name": "Capacity"}, "call_create_report")],
            [
                _call(
                    "save_document",
                    {
                        "version": 1,
                        "body": {"markdown": "# Capacity\n\n- coal\n- gas"},
                        "document": f"report:{REPORT_ID}",
                    },
                    "call_save_document",
                )
            ],
            [TextPart("The capacity report is saved.")],
        ],
    )


class _Walk:
    """A session walked through the app's chat graph, its spans told by the app."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.facts = {
            "specs_ready": False,
            "run_settled": False,
            "study_controls": True,
            "exec_available": True,
        }
        self.graph = graph.chat_graph()
        engine = Engine(
            self.graph, InMemoryStore(), facts=lambda _, name: self.facts[name]
        )
        self.session: GraphSession = engine.start(graph.CHAT, session_id=session_id)

    def step_of(self, branch_id: str) -> str:
        return self.session.branch(branch_id).step_ids[-1]

    def walk(self, step_id: str, *, gates: bool = False) -> telemetry.StepWalk:
        return step_walk(self.session, self.graph, step_id, gates=gates)

    @contextlib.contextmanager
    def turn(self, name: str) -> Iterator[str]:
        """Span one turn on main's current step, as `ModelRunner.run` does."""
        step_id = self.step_of(graph.MAIN)
        with telemetry.turn_span(
            self.session_id,
            MESSAGE_IDS[name],
            USER_ID,
            PROJECT_ID,
            prompt_kind="user",
            answers=[],
            own_words="",
            walk=self.walk(step_id, gates=True),
        ) as span:
            yield step_id
            telemetry.set_walk(span, self.walk(step_id, gates=True))

    def take_next(self, target: str, fields: dict[str, Any]) -> None:
        self.session.take_next(self.step_of(graph.MAIN), target, fields)

    def side_branch(
        self,
        target: str,
        fields: dict[str, Any],
        report: dict[str, Any],
        values: dict[str, Any] | None = None,
    ) -> None:
        """Run a blocking call to its report inside its node span."""
        branch_id = self.session.spawn(self.step_of(graph.MAIN), target, fields)
        step_id = self.step_of(branch_id)
        with telemetry.node_span(self.walk(step_id)) as span:
            for key, value in (values or {}).items():
                self.session.write(step_id, key, value)
            self.session.report(step_id, report)
            telemetry.set_walk(span, self.walk(step_id))

    def watch(self, monitor_id: str) -> str:
        """Spawn a watch and return its branch, as `watch.spawn_watch` does."""
        branch_id = self.session.spawn(
            self.step_of(graph.MAIN), "watch", {"monitor_id": monitor_id}
        )
        self.session.wait(self.step_of(branch_id), WaitFor.EVENT)
        telemetry.emit_node(self.walk(self.step_of(branch_id)))
        return branch_id

    def wake(self, branch_id: str, monitor_id: str) -> None:
        """Report the watch outside any turn, as `watch.report_wake` does."""
        step_id = self.step_of(branch_id)
        event = {"monitor_id": monitor_id, "wake": "fired", "note": "run finished"}
        self.session.deliver(step_id, event)
        JobRunner(self.graph).run(self.session, step_id)
        telemetry.emit_node(self.walk(step_id))


async def _run_walk_session(session_id: str) -> None:
    """Walk chat, scope, bundle, chat and scope again, with side branches."""
    clock = itertools.count(_WALK_EPOCH_NS, _WALK_TICK_NS)
    with mock.patch("opentelemetry.sdk.trace.time_ns", clock.__next__):
        walk = _Walk(session_id)
        with walk.turn("diagnose"):
            walk.side_branch(
                "diagnosis",
                {"run_id": "run-1"},
                {
                    "outcome": "diagnosed",
                    "run_id": "run-1",
                    "cause": "infeasible CO2 limit",
                    "plain_summary": "The CO2 limit is too tight.",
                },
            )
            first_watch = walk.watch("monitor-1")
        with walk.turn("enter_scope"):
            walk.take_next(
                "study_scope",
                {"settled": "A Germany 2030 study.", "watches": (first_watch,)},
            )
        walk.facts["specs_ready"] = True
        with walk.turn("scope"):
            pass
        walk.wake(first_watch, "monitor-1")
        with walk.turn("enter_bundle"):
            walk.take_next("study_bundle", {})
        with walk.turn("bundle"):
            walk.side_branch(
                "bundle_review",
                {},
                {"outcome": "reviewed", "plain_summary": "The bundle is sound."},
                values={"bundle_hash": "b" * 8},
            )
            second_watch = walk.watch("monitor-2")
            walk.take_next("chat", {"watches": (second_watch,)})
        with walk.turn("resume"):
            walk.take_next("study_scope", {"watches": (second_watch,)})
        walk.facts["specs_ready"] = False
        with walk.turn("rescope"):
            pass


def _fake_hash(value: uuid.UUID) -> str:
    return hashlib.sha256(str(value).encode()).hexdigest()[:32]


def _ids() -> Any:
    counter = itertools.count(1)
    return lambda: uuid.UUID(int=next(counter), version=4)


def _collect(
    level: telemetry.Level,
    session: Callable[[], Awaitable[None]] = _run_session,
    first_id: int = 1,
) -> list[dict[str, Any]]:
    """Run `session` at `level`, returning the spans as ingested rows.

    `first_id` starts the trace, span and stable ids, so sessions that share a
    store never collide.
    """
    sys.path.insert(0, str(CONSOLE))
    from console.ingest.otlp import decode_traces

    exporter = InMemorySpanExporter()
    telemetry.reset()
    env = {"OTEL_SERVICE_NAME": SERVICE_NAME}
    with (
        mock.patch.dict("os.environ", env),
        mock.patch.object(
            telemetry,
            "TracerProvider",
            partial(TracerProvider, id_generator=_CountingIds(first_id)),
        ),
        mock.patch.object(telemetry, "hash_id", _fake_hash),
        mock.patch.object(calls, "call", _no_profile),
        mock.patch.object(asks, "uuid4", _ids()),
    ):
        provider = telemetry.configure(exporter=exporter, level=level)
        assert provider is not None
        try:
            asyncio.run(session())
            provider.force_flush()
        finally:
            telemetry.reset()
    spans = exporter.get_finished_spans()
    records = decode_traces(encode_spans(spans).SerializeToString())
    turns = {
        r.trace_id: r.attributes for r in records if r.name == telemetry.TURN_SPAN_NAME
    }
    rows = []
    stable: dict[str, str] = {}
    for record in sorted(records, key=lambda r: (r.start_ns, r.span_id)):
        owner = turns.get(record.trace_id)
        for key in _RANDOM_ID_ATTRS:
            if key in record.attributes:
                value = record.attributes[key]
                stable.setdefault(
                    value, str(uuid.UUID(int=len(stable) + first_id, version=4))
                )
                record.attributes[key] = stable[value]
        rows.append(
            asdict(
                replace(
                    record,
                    resource={**record.resource, "service.instance.id": INSTANCE_ID},
                    session_id=(owner or record.attributes)[telemetry.ATTR_SESSION_ID],
                    message_id=owner and owner[telemetry.ATTR_MESSAGE_ID],
                )
            )
        )
    return rows


def _fixtures() -> dict[str, Callable[[], Any]]:
    """Return each fixture's content by name, built when called."""
    return {
        "session_content": partial(_collect, "content"),
        "session_metadata": partial(
            _collect, "metadata", partial(_run_session, METADATA_SESSION_ID), 500
        ),
        "session_report": partial(_collect, "content", _run_report_session, 1000),
        "session_walk_content": partial(
            _collect, "content", partial(_run_walk_session, WALK_SESSION_ID), 2000
        ),
        "session_walk_metadata": partial(
            _collect,
            "metadata",
            partial(_run_walk_session, WALK_METADATA_SESSION_ID),
            2500,
        ),
        "graph_definition": lambda: describe_graph(graph.chat_graph()).model_dump(
            mode="json"
        ),
    }


def main(names: list[str]) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    fixtures = _fixtures()
    for name in names or fixtures:
        content = fixtures[name]()
        path = FIXTURES / f"{name}.json"
        path.write_text(json.dumps(content, indent=1, sort_keys=True) + "\n")
        print(path.relative_to(ROOT))


if __name__ == "__main__":
    main(sys.argv[1:])
