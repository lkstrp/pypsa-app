"""The study_results node: read a settled run, report it and close the study."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport, DiagnosisReport
from pypsa_app.backend.graph._study import SettledRun
from pypsa_app.backend.graph._watch import WatchReport

node = Interactive(
    id="study_results",
    title="Results",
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
        Spawn("watch", blocking=False, report=WatchReport),
    ),
    tools=(
        "study_specs",
        "study_bundle",
        "study_close",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "charts",
        "networks",
        "exec",
        "runs",
        "backends",
        "stage",
        "feedback",
    ),
)
