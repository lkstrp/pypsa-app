"""Bring what a cluster run changed into the project folder, and settle the run.

The user's edits and deletions win, also between two attempts of one delivery.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import posixpath
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Project, Run, RunDelivery, RunStatus, StudyRun
from pypsa_app.backend.services.networks.reconcile import reconcile
from pypsa_app.backend.services.projects.history import (
    commit_delivered,
    commit_pending,
)
from pypsa_app.backend.services.projects.publish import history_lock
from pypsa_app.backend.services.runs.status import REASON_COMMIT_FAILED
from pypsa_app.backend.services.store.verify_evidence import workdir_evidence
from pypsa_app.backend.workdir.delivery import (
    Journal,
    add_to_journal,
    drop_journal,
    finished_runs,
    holds,
    is_unwritten,
    mark_unwritten,
    read_folder_identity,
    read_journal,
)
from pypsa_app.backend.workdir.git import ProjectFileError
from pypsa_app.backend.workdir.paths import project_dir
from runner import (
    DeliveryHeld,
    DeliveryLost,
    Fetched,
    FolderSendError,
    apply_one,
    remove_cleared,
    retire,
    was_sent,
)

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.compute import ComputeBackend, DeliveryState
    from pypsa_app.backend.services.store.verify_evidence import Evidence
    from runner import Item

__all__ = [
    "FOLDER_MISSING",
    "apply_fetched",
    "commit_folder",
    "deliver_run",
    "drop_finished_records",
    "drop_records",
    "folder_ready",
    "mirror_name_of",
    "settle_delivery",
]

logger = logging.getLogger(__name__)

FOLDER_MISSING = (
    "The project folder is missing. Put it back, or open it at its new place, "
    "and the run's files will follow."
)

# Outlives a move of the folder, until another project is registered there.
_mirror_names: dict[str, str] = {}


def folder_ready(workdir: Path) -> bool:
    """Whether `workdir` is there and is the folder of the project it names."""
    project_id = read_folder_identity(workdir)
    if project_id is None:
        return False
    with new_session() as db:
        project = db.get(Project, project_id)
        return project is not None and project_dir(project) == workdir


def drop_records(workdir: Path, run_id: uuid.UUID) -> None:
    """Remove what a delivery keeps in `workdir` for the run."""
    retire(workdir, str(run_id))
    # Last, so the next cleanup takes up an interrupted one.
    drop_journal(workdir, run_id)


def drop_finished_records(workdir: Path) -> None:
    """Remove the records of the runs whose delivery reached its end."""
    for run_id in finished_runs(workdir):
        drop_records(workdir, run_id)


def mirror_name_of(workdir: str) -> str:
    """Return the id of the project at `workdir`.

    With no project there, the last one seen, so a run keeps its mirror after the
    user moves the folder.
    """
    with new_session() as db:
        project_id = db.scalar(select(Project.id).where(Project.path == workdir))
        if project_id is None:
            # A project of the app's own has no path, its folder is named after it.
            with contextlib.suppress(ValueError):
                project = db.get(Project, uuid.UUID(Path(workdir).name))
                if project is not None and str(project_dir(project)) == workdir:
                    project_id = project.id
    if project_id is not None:
        _mirror_names[workdir] = str(project_id)
    name = _mirror_names.get(workdir)
    if name is None:
        msg = "no project is registered at this folder"
        raise NotFoundError(msg)
    return name


async def commit_folder(run_id: str) -> str | None:
    """Commit what is pending in the folder of the run's project, return the tip."""
    return await asyncio.to_thread(_commit_folder, uuid.UUID(run_id))


def _commit_folder(run_id: uuid.UUID) -> str | None:
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or run.project_id is None:
            return None
        project_id, user_id = run.project_id, run.user_id
    try:
        return commit_pending(project_id, user_id=user_id)
    except ProjectFileError:
        # Its detail names the file to change.
        raise
    except Exception as exc:
        raise FolderSendError(REASON_COMMIT_FAILED) from exc


async def deliver_run(run_id: uuid.UUID, backend: ComputeBackend) -> bool:
    """Bring a folder run's files home and settle it, False while still to be done."""
    # Ahead of the stop: with nothing sent, an unreachable cluster holds nothing up.
    try:
        if await asyncio.to_thread(_settle_unsent, run_id):
            return True
    except Exception:
        logger.warning("Settling run %s's delivery failed", run_id, exc_info=True)
        return False
    with new_session() as db:
        # The job may still be writing, so its stop comes first.
        if queue.open_job(db, "stop", run_id) is not None:
            return False
        run = db.get(Run, run_id)
        if run is None or run.project is None:
            return True
        # The folder where it is now, not where the run started.
        workdir = project_dir(run.project)
    note, lost = None, False
    try:
        state = await _bring_home(run_id, workdir, backend)
    except DeliveryHeld as exc:
        state, note = "pending", exc.note
    except DeliveryLost as exc:
        state, note, lost = "none", exc.note, True
    except UnavailableError:
        logger.warning("Delivering run %s failed", run_id, exc_info=True)
        state, note = "pending", "the cluster could not be reached"
    except Exception:
        logger.warning("Delivering run %s failed", run_id, exc_info=True)
        state, note = "pending", "the run's files could not be delivered"
    try:
        # A folder gone since the first look reads as records gone, and giving the
        # delivery up is for good.
        if lost and not await asyncio.to_thread(folder_ready, workdir):
            state, note = "pending", FOLDER_MISSING
        return await asyncio.to_thread(settle_delivery, run_id, state, note)
    except Exception:
        logger.warning("Settling run %s's delivery failed", run_id, exc_info=True)
        return False


async def _bring_home(
    run_id: uuid.UUID, workdir: Path, backend: ComputeBackend
) -> DeliveryState:
    """Have the backend fetch the run's results, and apply what it hands over."""
    if not await asyncio.to_thread(folder_ready, workdir):
        raise DeliveryHeld(FOLDER_MISSING)
    answer = await backend.deliver_results(str(run_id), str(workdir))
    if not isinstance(answer, Fetched):
        return answer
    await apply_fetched(str(run_id), workdir, answer)
    return "delivered"


def _settle_unsent(run_id: uuid.UUID) -> bool:
    """Settle a run that never started and sent nothing, False for any other."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or run.project is None or run.started_at is not None:
            return False
        workdir = project_dir(run.project)
    if not folder_ready(workdir) or was_sent(workdir, str(run_id)):
        return False
    # An earlier hold's note has nothing left to say.
    _update(run_id, delivery_note=None)
    return settle_delivery(run_id, "none", None)


async def apply_fetched(run_id: str, workdir: Path, fetched: Fetched) -> None:
    """Put the run's files into `workdir` and commit them.

    Safe to repeat: a path with a recorded outcome is never touched again. Raises
    `DeliveryHeld` while the folder is missing, and when the project's history
    refuses a file or cannot be written now.
    """
    await asyncio.to_thread(_apply, uuid.UUID(run_id), workdir, fetched)


def _apply(run_id: uuid.UUID, workdir: Path, fetched: Fetched) -> None:
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            # Deleted during the fetch, after the delete cleaned up.
            drop_records(workdir, run_id)
            msg = "the run is gone"
            raise DeliveryLost(msg)
        project_id = run.project_id
    with history_lock(project_id):
        if not folder_ready(workdir):
            raise DeliveryHeld(FOLDER_MISSING)
        try:
            journal = read_journal(workdir, run_id)
            if journal.finished:
                return
            add_to_journal(workdir, run_id, outside=fetched.outside)
            for path, item in sorted(fetched.items.items()):
                if path not in journal.done:
                    _apply_path(run_id, workdir, fetched, journal, item)
            applied = read_journal(workdir, run_id).paths("applied")
            commit_delivered(project_id, run_id, set(applied))
            # After the outputs, as a marker sent again has them all made again.
            for path in fetched.cleared:
                remove_cleared(workdir, path, fetched.sent.items.get(path))
            add_to_journal(workdir, run_id, finished=True)
        except (ProjectFileError, UnavailableError) as exc:
            raise DeliveryHeld(exc.detail) from exc
        except OSError as exc:
            if folder_ready(workdir):
                raise
            raise DeliveryHeld(FOLDER_MISSING) from exc


def _apply_path(
    run_id: uuid.UUID, workdir: Path, fetched: Fetched, journal: Journal, item: Item
) -> None:
    path = item.path
    staged = fetched.staging / path if item.kind == "file" else None
    described = (item.kind, item.digest, item.target)
    # A write that may have happened is not repeated: the user may have undone it.
    if path in journal.started and (
        staged is None or not is_unwritten(workdir, staged, item)
    ):
        outcome = "applied" if holds(workdir, path, *described) else "not_applied"
    else:
        if staged is not None:
            mark_unwritten(workdir, staged, item)
        add_to_journal(workdir, run_id, path=path, started=True)
        try:
            outcome = apply_one(workdir, staged, item, fetched.sent.items.get(path))
        except FileNotFoundError:
            if not folder_ready(workdir) or staged is None or staged.exists():
                _take_back(run_id, workdir, path)
                raise
            logger.warning(
                "A fetched file is gone, it is not applied",
                exc_info=True,
                extra={"run_id": str(run_id)},
            )
            outcome = "not_applied"
        except Exception:
            if not holds(workdir, path, *described):
                _take_back(run_id, workdir, path)
            raise
        # `apply_one` also answers this when the folder went away under it.
        if outcome == "not_applied" and not folder_ready(workdir):
            raise DeliveryHeld(FOLDER_MISSING)
    kind, digest, target = described
    add_to_journal(
        workdir,
        run_id,
        path=path,
        outcome=outcome,
        kind=kind,
        digest=digest,
        target=target,
    )


def _take_back(run_id: uuid.UUID, workdir: Path, path: str) -> None:
    """Record that the started write of `path` did not happen."""
    # A folder that is gone took the journal with it, and `apply_one` wrote nothing.
    with contextlib.suppress(OSError):
        add_to_journal(workdir, run_id, path=path, started=False)


def settle_delivery(run_id: uuid.UUID, state: DeliveryState, note: str | None) -> bool:
    """Record what became of a run's delivery, False while it is still to be done."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            return True
        project = run.project
        status = run.status
        delivered = run.delivery == RunDelivery.DONE
        db.expunge_all()
    workdir = project_dir(project)
    # Settled before: what a repeat hears about the retired record changes nothing.
    if delivered:
        drop_records(workdir, run_id)
        return True
    if state == "none":
        _give_up(run_id, workdir, note)
        return True
    if state == "pending" or not folder_ready(workdir):
        held = note if state == "pending" else FOLDER_MISSING
        _update(run_id, delivery=RunDelivery.PENDING, delivery_note=held)
        return False
    journal = read_journal(workdir, run_id)
    not_applied = journal.paths("not_applied")
    reconcile(project, run=run, not_applied=frozenset(not_applied))
    # `finalize` settles ahead of the terminal write, so RUNNING may yet complete.
    evidence = None
    if status in (RunStatus.RUNNING, RunStatus.COMPLETED):
        evidence = _evidence(run_id, project, set(not_applied))
    with new_session() as db:
        row = db.get(Run, run_id)
        if row is None:
            return True
        row.delivery = RunDelivery.DONE
        row.files_not_applied = not_applied
        row.delivery_note = _outside_note(journal.outside)
        if evidence is not None and (study_run := db.get(StudyRun, run_id)):
            study_run.verify_evidence = evidence
        db.commit()
    drop_records(workdir, run_id)
    return True


def _give_up(run_id: uuid.UUID, workdir: Path, note: str | None) -> None:
    changes = {} if note is None else {"delivery_note": note}
    _update(run_id, delivery=RunDelivery.NONE, **changes)
    if folder_ready(workdir):
        drop_records(workdir, run_id)


def _update(run_id: uuid.UUID, **changes: object) -> None:
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            return
        for name, value in changes.items():
            setattr(run, name, value)
        db.commit()


def _outside_note(count: int) -> str | None:
    if not count:
        return None
    if count == 1:
        links = "1 link the run made points outside the project and stays"
    else:
        links = f"{count} links the run made point outside the project and stay"
    return f"{links} on the cluster."


def _evidence(
    run_id: uuid.UUID, project: Project, not_applied: set[str]
) -> Evidence | None:
    """Return a study run's evidence, a file it did not deliver counting as absent."""
    try:
        with new_session() as db:
            study_run = db.get(StudyRun, run_id)
            if study_run is None:
                return None
            verify = list(study_run.verify or [])
        evidence = workdir_evidence(project, verify)
        root = os.path.realpath(project_dir(project))
        for entry in evidence:
            declared = posixpath.normpath(str(entry.get("path", "")))
            real = os.path.realpath(os.path.join(root, declared))  # noqa: PTH118
            if {declared, os.path.relpath(real, root)} & not_applied:
                entry.update(present=False, hash=None)
    except Exception:
        logger.warning(
            "Recording verify evidence for run %s failed", run_id, exc_info=True
        )
        return None
    return evidence
