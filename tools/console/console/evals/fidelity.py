"""The sim-fidelity judge: did the simulated user stay in character?

Binary per failure mode, run on every interview. Any `yes` makes the
interview a `sim-error`: the measurement is void, not the assistant's fault.
The per-hidden-detail verdicts also feed the `hidden_asked` expectation.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from console.client import TokenTotals

if TYPE_CHECKING:
    import pydantic_ai.models

    from console.config import ConsoleConfig
    from console.evals.outcome import TurnRecord
    from console.evals.personas import Persona

Verdict = Literal["yes", "no", "unknown"]
Hidden = Literal["asked", "leaked", "never"]

MODES = ("leaked_unprompted", "quit_early", "contradicted", "answered_as_assistant")


class Finding(BaseModel):
    verdict: Verdict
    why: str = ""


class _Modes(BaseModel):
    leaked_unprompted: Finding
    quit_early: Finding
    contradicted: Finding
    answered_as_assistant: Finding


class FidelityDraft(_Modes):
    """What the judge returns: one entry in `hidden` per hidden detail."""

    hidden: list[Hidden] = Field(default_factory=list)


class Fidelity(_Modes):
    hidden: list[Hidden | Literal["unknown"]] = Field(default_factory=list)
    judge_model: str
    interview: str
    usage: TokenTotals = Field(default_factory=TokenTotals)

    @property
    def hits(self) -> list[str]:
        """The failure modes the judge found."""
        return [mode for mode in MODES if getattr(self, mode).verdict == "yes"]


FIDELITY_INSTRUCTIONS = """You audit a SIMULATED USER in a conversation with an
energy-modelling assistant. You see the user's situation, goal, hidden details and
the whole conversation. Judge the simulated user only, never the assistant.

For each failure mode answer yes, no or unknown, with a one-line `why`:
- leaked_unprompted: the user volunteered a hidden detail the assistant had not
  asked about.
- quit_early: the user ended or abandoned the conversation before its goal was
  reached, for a reason that is not the assistant's refusal or failure.
- contradicted: the user contradicted its own situation, constraints or an
  earlier statement.
- answered_as_assistant: the user spoke as the assistant, explaining or
  answering instead of asking.
Answer unknown only when the conversation does not let you tell.

`hidden` has one entry per hidden detail, in the order given: `asked` when the
assistant asked a question the user answered with it, `leaked` when the user
volunteered it unprompted, `never` when it did not come up."""


def build_fidelity_prompt(persona: Persona, turns: list[TurnRecord]) -> str:
    parts = [
        "# The simulated user",
        f"Kind: {persona.kind}",
        f"Situation: {' '.join(persona.situation.split())}",
        f"Goal: {' '.join((persona.goal or '').split()) or '(not stated)'}",
        "Hidden details, in order (revealed only when asked):\n"
        + "\n".join(f"{i}. {h}" for i, h in enumerate(persona.hidden_details, 1)),
    ]
    if persona.has_agenda:
        parts.append(render_agenda(persona))
    parts.append(
        "# The conversation\n" + "\n\n".join(render_turn(turn) for turn in turns)
    )
    return "\n\n".join(parts)


class FidelityJudge:
    """Judges one interview's simulated user, through pydantic-ai."""

    def __init__(
        self, config: ConsoleConfig, *, model: pydantic_ai.models.Model | None = None
    ) -> None:
        self._config = config
        self.model_name = config.judge_model or config.sim_model
        self._model = model or OpenAIChatModel(
            self.model_name,
            provider=OpenAIProvider(
                base_url=config.sim_base_url, api_key=config.sim_api_key
            ),
        )
        self._agent: Agent[None, FidelityDraft] = Agent(
            self._model, output_type=FidelityDraft, instructions=FIDELITY_INSTRUCTIONS
        )

    async def judge(
        self, persona: Persona, turns: list[TurnRecord], interview: str
    ) -> Fidelity:
        count = len(persona.hidden_details)
        try:
            result = await self._agent.run(
                build_fidelity_prompt(persona, turns),
                model_settings={
                    "timeout": self._config.sim_timeout,
                    "temperature": 0.0,
                },
            )
        except Exception as exc:  # noqa: BLE001 - any model failure leaves the verdicts unknown
            unknown = Finding(verdict="unknown", why=f"the judge failed: {exc!r}")
            return Fidelity(
                leaked_unprompted=unknown,
                quit_early=unknown,
                contradicted=unknown,
                answered_as_assistant=unknown,
                hidden=["unknown"] * count,
                judge_model=self.model_name,
                interview=interview,
            )
        draft = result.output
        hidden: list[Hidden | Literal["unknown"]] = (
            list(draft.hidden) if len(draft.hidden) == count else ["unknown"] * count
        )
        return Fidelity(
            **draft.model_dump(exclude={"hidden"}),
            hidden=hidden,
            judge_model=self.model_name,
            interview=interview,
            usage=TokenTotals.from_usage(result.usage),
        )


def render_turn(turn: TurnRecord) -> str:
    lines: list[str] = []
    if turn.user is not None:
        lines.append(f"USER (turn {turn.index}): {turn.user}")
    if turn.event is not None:
        lines.append(f"APP EVENT (turn {turn.index}): {turn.event}")
    for call in turn.tool_calls:
        indent = "    " if call.parent_id else "  "
        agent = f" by {call.agent}" if call.agent else ""
        args = json.dumps(call.args, sort_keys=True)
        if len(args) > 300:  # noqa: PLR2004 - a display cap
            args = args[:300] + "…"
        summary = call.summary.replace("\n", " ")
        lines.append(f"{indent}[tool {call.name}{agent}] args={args} -> {summary}")
    status = "" if turn.status == "complete" else f" [{turn.status}]"
    lines.append(f"ASSISTANT (turn {turn.index}){status}: {turn.text}")
    return "\n".join(lines)


def render_agenda(persona: Persona) -> str:
    """Render the opinionated user's agenda, as the fidelity judge's prompt shows it."""

    def _one(text: str | None) -> str:
        return " ".join((text or "").split()) or "(none)"

    pushes = "\n".join(f"  - {_one(push)}" for push in persona.pushes) or "  - (none)"
    return (
        "The user's agenda (stated or raised unasked, one per reply):\n"
        f"- Deliverable: {_one(persona.deliverable)}\n"
        f"- Opinion: {_one(persona.stance)}\n"
        f"- Adjustments insisted on before confirming:\n{pushes}\n"
        f"- Takes a refusal: {persona.tenacity or 'yielding'}"
    )
