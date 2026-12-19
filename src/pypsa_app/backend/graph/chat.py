"""The chat node: the assistant conversation, one interactive step."""

from contextgraph import Interactive, Next, Tier

node = Interactive(
    id="chat",
    entry=True,
    tier=Tier.STANDARD,
    # Satisfies the edge check, the main branch must have an edge.
    next=(Next("chat"),),
    tools=(
        "exec",
        "runs",
        "reports",
        "charts",
        "networks",
        "stage",
        "knowledge",
        "policy",
        "backends",
        "study",
        "skills",
        "feedback",
        "subagents",
    ),
)
