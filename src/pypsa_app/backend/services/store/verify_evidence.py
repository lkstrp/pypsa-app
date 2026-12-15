"""A study run's verify evidence: which declared verify paths its own output holds.

Settlement reads this record instead of the shared project workdir, where a later run
of the same project could stand in for the run's own networks. A store-mode run takes
it from its proposal's file list, any other run from the workdir as it ends, while its
run job still holds the project. Neither source tells a file the run wrote from one an
earlier run left behind, so a stale network still counts as present.
"""

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.models import Project, StudyRun
from pypsa_app.backend.schemas.store import SnapshotFile
from pypsa_app.backend.workdir.tree import (
    _tier_blob_digest,
    is_lazy_link,
    resolve_workdir_file,
)

Evidence = list[dict[str, Any]]


def _entry(
    verify: dict[str, Any], *, present: bool, hash_: str | None
) -> dict[str, Any]:
    return {
        "stage": verify.get("stage"),
        "path": str(verify.get("path", "")),
        "present": present,
        "hash": hash_,
    }


def proposal_evidence(
    verify: Iterable[dict[str, Any]], files: Iterable[SnapshotFile]
) -> Evidence:
    """The evidence of a proposal: a verify path is present when the proposal's own
    files list it, never the merged tree or the hub workdir."""
    hashes = {f.path: f.hash for f in files}
    entries = []
    for v in verify:
        hash_ = hashes.get(str(v.get("path", "")))
        entries.append(_entry(v, present=hash_ is not None, hash_=hash_))
    return entries


def _workdir_entry(project: Project, verify: dict[str, Any]) -> dict[str, Any]:
    """A tier link is present with its blob name as hash, a plain file present with
    no hash, since settlement reads only `present` and a network can run to GBs."""
    try:
        path = resolve_workdir_file(project, str(verify.get("path", "")), fetch=False)
    except (NotFoundError, ForbiddenError):
        return _entry(verify, present=False, hash_=None)
    if digest := _tier_blob_digest(path):
        return _entry(verify, present=True, hash_=digest)
    present = not is_lazy_link(path) and path.is_file()
    return _entry(verify, present=present, hash_=None)


def workdir_evidence(project: Project, verify: Iterable[dict[str, Any]]) -> Evidence:
    """The evidence of a run that writes straight into the workdir, taken as it ends."""
    return [_workdir_entry(project, v) for v in verify]


def record_proposal_evidence(
    db: Session,
    run_id: uuid.UUID | None,
    files: Iterable[SnapshotFile],
    *,
    replay: bool = False,
) -> None:
    """Write a proposal's evidence onto its run's `StudyRun`.

    A replay only fills evidence the run lacks: Store answers it with the snapshot it
    already acknowledged, so its file list must not replace that snapshot's evidence.
    A proposal with no run, or whose run is not a study run, records nothing.
    """
    if run_id is None:
        return
    study_run = db.get(StudyRun, run_id)
    if study_run is None or (replay and study_run.verify_evidence is not None):
        return
    study_run.verify_evidence = proposal_evidence(study_run.verify or [], files)


__all__ = [
    "Evidence",
    "proposal_evidence",
    "record_proposal_evidence",
    "workdir_evidence",
]
