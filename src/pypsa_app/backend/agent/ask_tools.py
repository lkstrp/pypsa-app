"""The `ask` output tool: a batch of question cards that ends the turn."""

from pydantic_ai import ModelRetry, RunContext, ToolOutput

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.questions import AskPart, QuestionDraft
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.study import asks
from pypsa_app.backend.workflows.profile import profile_for_project


def _numbered(deps: TurnDeps) -> bool:
    """Return whether the turn's node holds the specs family, which numbers cards."""
    return "study_specs" in chat_graph().node(deps.node_id).tools


async def ask(ctx: RunContext[TurnDeps], questions: list[QuestionDraft]) -> AskPart:
    """Ask the user a batch of questions, drawn as cards. Ends the turn."""
    profile = await calls.call(
        ctx.deps,
        lambda _db, access: profile_for_project(access.project),
        action="ask",
        write=False,
    )
    try:
        return asks.place_batch(questions, profile, numbered=_numbered(ctx.deps))
    except asks.BatchError as e:
        raise ModelRetry(str(e)) from e


# `ask` is an output tool that ends the run, so it bypasses `effects.tool`.
ASK_OUTPUT: ToolOutput[AskPart] = ToolOutput(
    ask,
    name="ask",
    description=(
        "Ask the user 1 to 5 questions as cards and end your turn. "
        "Write your text first: nothing follows this call, and the answers "
        "arrive with the user's next message. "
        "Give each choice 2 to 4 options and never list an Other option: "
        "every choice gets one. Mark the option you would take as `default`; "
        "it shows as Recommended. Prefer a choice over a text question and "
        "use text only for what you cannot list. "
        "Answers arrive as one line per question: `Answer to the <key> "
        "question: <values>`, `Answer to the <key> question (other): <text>` "
        "for the user's own answer, or `The <key> question: unanswered`, plus "
        "an `In the user's own words: <text>` line for free text. Ask again "
        "only when an unanswered question matters."
    ),
)
