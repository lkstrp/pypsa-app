"""The chat node: the assistant conversation, one interactive step."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport, DiagnosisReport

node = Interactive(
    id="chat",
    entry=True,
    tier=Tier.STANDARD,
    # Satisfies the edge check, the main branch must have an edge.
    next=(Next("chat"),),
    spawn=(
        Spawn("diagnosis", blocking=True, report=DiagnosisReport),
        Spawn("bundle_review", blocking=True, report=BundleReviewReport),
    ),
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
    ),
)
