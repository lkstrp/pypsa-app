"""A study run's verify evidence: which declared verify paths its own output holds.

Settlement reads this record instead of the shared project workdir, where a later run
of the same project could stand in for the run's own networks. A store-mode run takes
it from its proposal's own rows, any other run from the workdir as it ends, while its
run job still holds the project. Neither source tells a file the run wrote from one an
earlier run left behind, so a stale network still counts as present.
"""

import uuid
from collections.abc import Iterable, Iterator
from posixpath import normpath
from typing import Any

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.models import Project, StudyRun
from pypsa_app.backend.schemas.store import SnapshotEntry, SnapshotFile
from pypsa_app.backend.workdir.tree import (
    _tier_blob_digest,
    is_lazy_link,
    resolve_workdir_file,
)
from runner.plugin.pypsa_app_snapshot.rules import link_destination, path_problem

Evidence = list[dict[str, Any]]
# Links followed to resolve one verify path, as the snapshot walk bounds them.
_MAX_HOPS = 40


def _entry(
    verify: dict[str, Any], *, present: bool, hash_: str | None
) -> dict[str, Any]:
    return {
        "stage": verify.get("stage"),
        "path": str(verify.get("path", "")),
        "present": present,
        "hash": hash_,
    }


def _ancestors(path: str) -> Iterator[str]:
    """Return `path`'s parent directories, shortest first.

    They are built one at a time so a deep link target costs only as many
    prefixes as the lookup reaches.
    """
    start = 0
    while (cut := path.find("/", start)) != -1:
        yield path[:cut]
        start = cut + 1


def _hidden(path: str) -> bool:
    """Whether `path` has a dot-prefixed segment, which the workdir check refuses."""
    return any(part.startswith(".") for part in path.split("/"))


def _row(path: str, hashes: dict[str, str]) -> str | None:
    """Return the hash of the row at `path`.

    None for a hidden row the workdir would hide.
    """
    return None if _hidden(path) else hashes.get(path)


def _resolve(
    path: str, hashes: dict[str, str], links: dict[str, str | None]
) -> str | None:
    """Return the hash `path` names in the proposal, following its own links.

    None when a link leaves the project, dangles, loops past `_MAX_HOPS` or lands
    on a hidden row.
    """
    for _ in range(_MAX_HOPS):
        if path in hashes:
            return _row(path, hashes)
        if path in links:
            dest = links[path]
        else:
            link = next((a for a in _ancestors(path) if a in links), None)
            if link is None:
                return None
            above = links[link]
            dest = None if above is None else f"{above}/{path[len(link) + 1 :]}"
        if dest is None:
            return None
        path = dest
    # The row the last allowed link lands on still counts, as in the snapshot walk.
    return _row(path, hashes)


def _lookup_key(declared: str) -> str | None:
    """Return `declared` as a snapshot path.

    None when it is absolute, has a `..` or a dot-prefixed segment, or is one the
    store refuses. Only `./` and repeated
    separators collapse, so a declaration the workdir check refuses never passes
    against another row.
    """
    if not declared or ".." in declared.split("/"):
        return None
    path = normpath(declared)
    if path == "." or _hidden(path) or path_problem(path) is not None:
        return None
    return path


def proposal_evidence(
    verify: Iterable[dict[str, Any]],
    files: Iterable[SnapshotFile],
    entries: Iterable[SnapshotEntry] = (),
) -> Evidence:
    """Return the evidence of a proposal.

    A verify path is present when the proposal's own files list it, directly or
    through its own links, never the merged tree or the hub workdir. The declared
    path is looked up normalised and kept as declared.
    """
    hashes = {f.path: f.hash for f in files}
    links = {
        e.path: link_destination(e.path, e.target or "")
        for e in entries
        if e.kind == "link"
    }
    evidence = []
    for v in verify:
        key = _lookup_key(str(v.get("path", "")))
        hash_ = None if key is None else _resolve(key, hashes, links)
        evidence.append(_entry(v, present=hash_ is not None, hash_=hash_))
    return evidence


def _workdir_entry(project: Project, verify: dict[str, Any]) -> dict[str, Any]:
    """Return a tier link as present with its blob name as hash.

    A plain file is present with no hash. Settlement reads only `present` and a
    network can run to GBs.
    """
    try:
        path = resolve_workdir_file(project, str(verify.get("path", "")), fetch=False)
    except (NotFoundError, ForbiddenError):
        return _entry(verify, present=False, hash_=None)
    if digest := _tier_blob_digest(path):
        return _entry(verify, present=True, hash_=digest)
    present = not is_lazy_link(path) and path.is_file()
    return _entry(verify, present=present, hash_=None)


def workdir_evidence(project: Project, verify: Iterable[dict[str, Any]]) -> Evidence:
    """Return the evidence of a run that writes straight into the workdir.

    It is taken as the run ends.
    """
    return [_workdir_entry(project, v) for v in verify]


def record_proposal_evidence(
    db: Session,
    run_id: uuid.UUID | None,
    files: Iterable[SnapshotFile],
    entries: Iterable[SnapshotEntry] = (),
    *,
    version: int,
    replace: bool = False,
) -> None:
    """Write a proposal's evidence onto its run's `StudyRun`, bound to `version`.

    A proposal with no run, or whose run is not a study run, records nothing.
    Without `replace` an existing evidence bound to `version` stays: a retry that
    writes no snapshot cannot change which declared paths count as present. An
    acknowledgement against another version is a new one and replaces it, as does
    a proposal that writes the run's snapshot (`replace`), so the evidence follows
    the accepted output.
    """
    if run_id is None:
        return
    study_run = db.get(StudyRun, run_id)
    if study_run is None:
        return
    if (
        study_run.verify_evidence is not None
        and study_run.verify_evidence_version == version
        and not replace
    ):
        return
    study_run.verify_evidence = proposal_evidence(
        study_run.verify or [], files, entries
    )
    study_run.verify_evidence_version = version


__all__ = [
    "Evidence",
    "proposal_evidence",
    "record_proposal_evidence",
    "workdir_evidence",
]
