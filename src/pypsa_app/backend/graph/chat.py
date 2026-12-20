"""The chat node: the assistant conversation, one interactive step."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport, DiagnosisReport
from pypsa_app.backend.graph._study import StudyOutcome

node = Interactive(
    id="chat",
    entry=True,
    tier=Tier.STANDARD,
    accepts=StudyOutcome,
    next=(Next("study_scope"),),
    description=(
        "Plain conversation with the assistant, also where a user lands on leaving "
        "a study."
    ),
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
        "feedback",
    ),
)
