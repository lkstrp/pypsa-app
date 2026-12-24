"""The diagnosis node: why a run failed, and a dry-run-checked config fix."""

from contextgraph import Autonomous, Tier
from pypsa_app.backend.graph._reports import Accepts, DiagnosisReport

__all__ = ["Accepts", "DiagnosisReport", "node"]

node = Autonomous(
    id="diagnosis",
    title="Diagnosis",
    tier=Tier.STANDARD,
    accepts=Accepts,
    report=DiagnosisReport,
    tools=("diagnosis",),
    description=(
        "Works out why a failed run failed and prepares a dry-run-validated config "
        "fix. Reports not_diagnosable for a run that has not finished."
    ),
)
