"""Field models shared by node files, which the loader imports as separate modules."""

from typing import Literal, Self

from pydantic import model_validator

from contextgraph import Fields
from pypsa_app.backend.schemas.study import Fix, ReviewFinding, RunJobCauseClass


def _require(report: Fields, names: tuple[str, ...]) -> None:
    """Raise when any of `names` is unset, so the model retries its report."""
    missing = [n for n in names if getattr(report, n) is None]
    if missing:
        outcome = getattr(report, "outcome", "")
        msg = f"outcome '{outcome}' needs {', '.join(missing)}"
        raise ValueError(msg)


class Accepts(Fields):
    """Which run failed."""

    run_id: str


class DiagnosisReport(Fields):
    """What went wrong with a run and, for a config matter, the fix.

    `not_diagnosable` fills `status` and `reason`, `diagnosed` the rest.
    """

    outcome: Literal["diagnosed", "not_diagnosable"]
    run_id: str
    cause: str | None = None
    cause_class: RunJobCauseClass | None = None
    evidence: str | None = None
    fix: Fix | None = None
    dry_run_ok: bool | None = None
    dry_run_tail: str | None = None
    plain_summary: str | None = None
    status: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _filled(self) -> Self:
        if self.outcome == "diagnosed":
            _require(self, ("cause", "plain_summary"))
        else:
            _require(self, ("reason",))
        return self


class BundleReviewReport(Fields):
    """The review of one bundle, or why it cannot be reviewed.

    `not_reviewable` fills `reason`, `reviewed` the rest.
    """

    outcome: Literal["reviewed", "not_reviewable"]
    findings: tuple[ReviewFinding, ...] = ()
    dry_run_ok: bool | None = None
    dry_run_tail: str | None = None
    plain_summary: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _filled(self) -> Self:
        if self.outcome == "not_reviewable":
            _require(self, ("reason",))
        else:
            _require(self, ("plain_summary",))
        return self
