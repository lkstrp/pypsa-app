"""The study_results node: read a settled run, report it and close the study."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport, DiagnosisReport
from pypsa_app.backend.graph._study import SettledRun

node = Interactive(
    id="study_results",
    tier=Tier.STANDARD,
    accepts=SettledRun,
    next=(Next("chat"),),
    description=(
        "Reads the settled run of the study, writes its findings and closes "
        "the study. Take it with the run id once the bundle's run has a verdict."
    ),
    spawn=(
        Spawn("bundle_review", blocking=True, report=BundleReviewReport),
        Spawn("diagnosis", blocking=True, report=DiagnosisReport),
    ),
    tools=(
        "study_specs",
        "study_bundle",
        "study_close",
        "knowledge",
        "policy",
        "reports",
        "charts",
        "networks",
        "exec",
        "runs",
        "backends",
        "stage",
        "feedback",
    ),
)
