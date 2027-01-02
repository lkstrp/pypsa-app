"""Which sources are converted before anybody opens them."""

from __future__ import annotations

import math
from posixpath import normpath
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import SourceOrigin, Study, StudyRun
from pypsa_app.backend.services.networks.producers import epoch_ns
from pypsa_app.backend.workflows.profile import profile_for_project, result_pattern

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import NetworkSourceVerdict, Project
    from pypsa_app.backend.workdir.networks import ScannedRecord, ScannedSource


def ahead_of(
    db: Session,
    project: Project,
    records: Sequence[ScannedRecord],
    verdicts: dict[str, NetworkSourceVerdict],
) -> Callable[[ScannedSource], bool]:
    """Return the test for a source to be converted ahead.

    That is a solved result, an upload, or a file a study run checks. A file
    written after its study run settled is another version, which nobody checked.
    """
    profile = profile_for_project(project)
    pattern = result_pattern(profile) if profile is not None else None
    checked_until: dict[str, float] = {}
    for verify, settled_at in db.execute(
        select(StudyRun.verify, StudyRun.settled_at)
        .join(Study, Study.id == StudyRun.study_id)
        .where(Study.project_id == project.id)
    ):
        until = math.inf if settled_at is None else epoch_ns(settled_at)
        for entry in verify or []:
            path = normpath(entry["path"])
            checked_until[path] = max(until, checked_until.get(path, until))
    uploaded = {
        record.path
        for record in records
        if record.stamp is not None and record.stamp.origin == "upload"
    }

    def ahead(source: ScannedSource) -> bool:
        verdict = verdicts.get(source.path)
        return (
            (pattern is not None and pattern.fullmatch(source.path) is not None)
            or source.written_ns <= checked_until.get(source.path, -math.inf)
            or source.record in uploaded
            # Kept on the verdict once a failed conversion discarded the record.
            or (verdict is not None and verdict.origin is SourceOrigin.UPLOAD)
        )

    return ahead
