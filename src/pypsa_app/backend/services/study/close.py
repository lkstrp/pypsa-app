"""Closing a study over a settled run."""

from uuid import UUID

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import AgentSession, ProjectRole, Run, StudyRun
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.services.study.lifecycle import mark_closed, open_study_of


def close_study_for_run(
    db: Session, access: Access, session: AgentSession, run_id: UUID
) -> None:
    """Close the session's open study over a settled run.

    The run must have settled `pass` with a ready solved network. Commits.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    study = open_study_of(db, session.id)
    run = db.get(Run, run_id)
    if (
        study is None
        or run is None
        or run.project_id != project.id
        or run.study_id != study.id
    ):
        msg = "run does not belong to this study"
        raise UnprocessableError(msg)
    row = db.get(StudyRun, run_id)
    if row is None or row.verdict is None:
        msg = "the run is not settled"
        raise ConflictError(msg)
    if row.verdict != "pass":
        msg = f"the run settled {row.verdict}, only a pass closes the study"
        raise ConflictError(msg)
    solved = next(
        (entry["path"] for entry in row.verify if entry["stage"] == "solved"), None
    )
    # The verify path names the workflow file, its record may list under either path.
    ready = solved is not None and any(
        entry.state == "ready" and solved in (entry.path, entry.source_path)
        for entry in scan(db, project, live=True).entries
    )
    if not ready:
        msg = "the run's solved verify network is not a ready record"
        raise ConflictError(msg)
    mark_closed(db, study, run.id)
    db.commit()
