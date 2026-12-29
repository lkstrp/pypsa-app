"""Settling a study run: a terminal status mapped to a verdict on its `StudyRun` row.

The settle job's body. It executes nothing: it reads the run's status and failed
job, and checks that the run's recorded verify evidence holds every declared verify
network. It never looks at the shared workdir, which a later run may have rewritten.
"""

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    Run,
    RunDelivery,
    RunJobCauseClass,
    RunStatus,
    StudyRun,
    utcnow,
)
from pypsa_app.backend.schemas.study import Finding, StudyVerdict, Verdict
from pypsa_app.backend.services.runs.record import earliest_failed_job

logger = logging.getLogger(__name__)

_CHECKER = "study-settlement"
_CANCELLED_MSG = "The run was cancelled before it finished"
_CRASHED_MSG = "The run crashed before it finished"
# A missing network of these stages fails the run, a collected one only warns.
_REQUIRED_STAGES = frozenset({"solved", "prepared"})

_Settled = tuple[StudyVerdict, Verdict, RunJobCauseClass | None]


def _one_fail(code: str, msg: str) -> Verdict:
    verdict = Verdict(checker=_CHECKER)
    verdict.fail(code, msg)
    return verdict


def _failed(db: Session, run: Run) -> _Settled:
    """Return the verdict of a FAILED run from its earliest failed job's cause class."""
    verdict = Verdict(checker=_CHECKER)
    job = earliest_failed_job(db, run.id)
    if job is None or job.cause_class is None:
        return "fail", verdict, None
    cause_class = job.cause_class
    settled: StudyVerdict
    if cause_class is RunJobCauseClass.EXTERNAL_TRANSIENT:
        settled = "transient"
    elif cause_class is RunJobCauseClass.SCHEDULER_INFRA:
        settled = "infra-error"
    else:
        settled = "fail"
    verdict.warn(
        cause_class.value, job.cause or f"{job.rule} failed: {cause_class.value}"
    )
    return settled, verdict, cause_class


def _completed(study_run: StudyRun) -> _Settled:
    """Return the verdict of a COMPLETED run.

    Its evidence must hold every declared verify network, and a run with none
    recorded is an infra error.
    """
    verdict = Verdict(checker=_CHECKER)
    entries = study_run.verify or []
    if not entries:
        verdict.skip(
            "no-network-declared",
            "no verify network declared -- network presence not checked",
        )
        return "pass", verdict, None
    if study_run.verify_evidence is None:
        verdict.fail(
            "verify-evidence-missing",
            "the run recorded no evidence of its verify networks",
        )
        return "infra-error", verdict, None
    present = {
        str(e.get("path", "")) for e in study_run.verify_evidence if e.get("present")
    }
    for entry in entries:
        path = str(entry.get("path", ""))
        if path in present:
            verdict.ok("network-present", path)
        elif entry.get("stage") in _REQUIRED_STAGES:
            verdict.fail("network-missing", path)
        else:
            verdict.warn("network-missing", path)
    return ("fail" if verdict.failed else "pass"), verdict, None


def _compute(db: Session, run: Run, study_run: StudyRun | None) -> _Settled:
    if study_run is None:
        return (
            "infra-error",
            _one_fail("study-run-unlinked", "the run has no study submission row"),
            None,
        )
    if run.status is RunStatus.COMPLETED:
        return _completed(study_run)
    if run.status is RunStatus.FAILED:
        return _failed(db, run)
    verdict = Verdict(checker=_CHECKER)
    if run.status is RunStatus.CANCELLED:
        verdict.warn("run-cancelled", _CANCELLED_MSG)
    else:
        verdict.warn("run-crashed", _CRASHED_MSG)
    return "infra-error", verdict, None


def _write(
    db: Session,
    run: Run,
    study_run: StudyRun | None,
    verdict: StudyVerdict,
    findings: list[Finding],
    cause: RunJobCauseClass | None,
) -> StudyRun:
    if study_run is None:
        study_run = StudyRun(
            run_id=run.id,
            study_id=run.study_id,
            bundle={},
            verify=[],
            submitted_at=run.created_at or utcnow(),
        )
        # A run with no study has no row to hang the verdict on.
        if run.study_id is not None:
            db.add(study_run)
    study_run.verdict = verdict
    study_run.findings = [finding.model_dump() for finding in findings]
    study_run.cause = cause
    study_run.settled_at = utcnow()
    db.flush()
    return study_run


def settle_study_run(db: Session, run: Run) -> StudyRun:
    """Write the verdict columns of the run's `StudyRun` row and flush.

    The caller commits.

    Total: any internal error settles `infra-error` with the `settlement-error`
    finding instead of raising. A run without its row gets one with an empty bundle
    and a `study-run-unlinked` finding.
    """
    study_run = db.get(StudyRun, run.id)
    try:
        verdict, checks, cause = _compute(db, run, study_run)
    except Exception:  # a checker bug must not break the settlement
        logger.warning("Study settlement crashed for run %s", run.id, exc_info=True)
        verdict, cause = "infra-error", None
        checks = _one_fail(
            "settlement-error", "internal error while settling the study run"
        )
    return _write(db, run, study_run, verdict, checks.findings, cause)


def settle_given_up(db: Session, run_id: UUID, attempts: int) -> None:
    """Settle `infra-error` for a run whose settle job ran out of attempts."""
    run = db.get(Run, run_id)
    if run is None:
        return
    checks = _one_fail(
        "settlement-gave-up", f"settlement gave up after {attempts} attempts"
    )
    _write(db, run, db.get(StudyRun, run_id), "infra-error", checks.findings, None)


def settle_undelivered(db: Session, run_id: UUID, attempts: int) -> None:
    """Settle `infra-error` for an unsettled run whose results are still undelivered.

    A later landing queues the `settle` job, which overwrites this verdict. Only a
    pending delivery (`delivery` pending) gets it, as a delivered one whose hub sync
    is held is not undelivered, and a run with `none` has nothing to deliver.
    """
    run = db.get(Run, run_id)
    study_run = db.get(StudyRun, run_id)
    if run is None or run.delivery != RunDelivery.PENDING:
        return
    if study_run is not None and study_run.verdict is not None:
        return
    checks = _one_fail(
        "proposal-undelivered", f"proposal still undelivered after {attempts} attempts"
    )
    _write(db, run, study_run, "infra-error", checks.findings, None)


__all__ = ["settle_given_up", "settle_study_run", "settle_undelivered"]
