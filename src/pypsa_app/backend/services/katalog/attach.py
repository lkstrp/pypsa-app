"""Attach a Katalog run to a project as links into the disk store.

`katalog/<run>/` holds the chosen networks and their records, laid out as the
entry names them, beside the entry and its config. The entry is written last, so
an attach cut short reads as not attached and the next one completes it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import yaml

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.katalog import blobs
from pypsa_app.backend.services.katalog.attached import (
    ENTRY_FILE,
    AttachedRun,
    Standing,
    attached_run,
    holds,
    object_digest,
    resolved_folders,
    run_dir,
    standing,
)
from pypsa_app.backend.services.katalog.index import read_index
from pypsa_app.backend.services.networks.scan import queue_record_conversion
from pypsa_app.backend.services.projects.locks import history_lock
from pypsa_app.backend.services.projects.publish import HubStore, request_publish
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.workdir.networks import exclude_records, record_rel_for
from pypsa_app.backend.workdir.paths import local_store, project_dir
from pypsa_app.backend.workdir.record import MANIFEST_FILE, RECORD_FORMAT, read_stamp
from pypsa_app.backend.workdir.tree import resolve_visible, store_file, tier_blob_digest
from pypsa_app.backend.workdir.verified import open_verified
from runner.plugin.pypsa_app_snapshot import StoreError, upload_blob

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.katalog import KatalogRun, RunFile, RunRecord
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.katalog.index import IndexView

__all__ = ["AttachResult", "attach_run"]

_CONFIG_FILE = "config.yaml"
_READ_ONLY = 0o444


@dataclass(frozen=True)
class AttachResult:
    """What one attach did, by path relative to the project.

    `version` is the one the project holds, `converting` the networks whose record
    is converted here.
    """

    run: str
    version: int
    placed: list[str]
    present: list[str]
    converting: list[str]
    standing: Standing
    note: str | None


@dataclass(frozen=True)
class _Plan:
    run: KatalogRun
    files: list[RunFile]
    replaced: AttachedRun | None


def attach_run(
    db: Session,
    access: Access,
    run_id: str,
    files: Sequence[str] | None = None,
    *,
    replace: bool = False,
) -> AttachResult:
    """Place the files of a Katalog run in the project, all of them without `files`.

    What is there already is left alone, and so is an attached older version unless
    `replace`. With a bucket the private store holds every file before it is placed.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    require_workdir_writable(db, project)
    view = read_index()
    if view.index is None:
        raise UnavailableError(view.note or "the Katalog cannot be read")
    project_id, model = project.id, project.model_id
    workdir = project_dir(project)
    plan = _plan(view, workdir, model, run_id, files, replace=replace)
    if isinstance(plan, AttachResult):
        return plan
    # No read transaction is held through the transfers.
    db.commit()
    with blobs.http_client() as client:
        fetched = {sha: blobs.fetch(sha, client) for sha in _missing(workdir, plan)}
    if bucket() is not None:
        store = HubStore(new_session, durable_tier(), project_id)
        for sha, source in fetched.items():
            try:
                upload_blob(store, sha, source.stat().st_size, source)
            except StoreError as exc:
                # Its text holds the presigned URL.
                msg = f"The files of {run_id} could not be stored, try again"
                raise UnavailableError(msg) from exc
    with history_lock(project_id):
        require_workdir_writable(db, project)
        plan = _plan(view, workdir, model, run_id, files, replace=replace)
        if isinstance(plan, AttachResult):
            return plan
        if not _missing(workdir, plan) <= fetched.keys():
            msg = f"The files of {run_id} changed meanwhile, attach it again"
            raise ConflictError(msg)
        result = _place(project, plan, view)
        queue_record_conversion(db, project)
        request_publish(db, project.id, cause="write")
        db.commit()
    return result


def _plan(
    view: IndexView,
    workdir: Path,
    model: str | None,
    run_id: str,
    files: Sequence[str] | None,
    *,
    replace: bool,
) -> _Plan | AttachResult:
    """Decide what to place, or report the attached version that stays."""
    index = view.index
    assert index is not None  # noqa: S101
    current = index.run(run_id)
    attached = attached_run(workdir, run_id)
    keeps = attached is not None and set(files or ()) <= set(attached.files)
    if current is None:
        if attached is not None and keeps and not replace:
            return _report(workdir, attached, view)
        withdrawn = [
            r for r in index.retired if r.id == run_id and r.state == "withdrawn"
        ]
        if withdrawn:
            last = max(withdrawn, key=lambda r: r.version)
            msg = f"{run_id} was withdrawn on {last.date}: {last.reason}"
            raise ConflictError(msg)
        msg = f"The Katalog has no run {run_id}"
        raise NotFoundError(msg)
    if current.model != model:
        msg = f"{run_id} is a run of {current.model}, not of this project's model"
        raise UnprocessableError(msg)
    outdated = attached is not None and attached.run.version != current.version
    if outdated and not replace:
        if not keeps:
            msg = (
                f"{run_id} version {attached.run.version} is attached and takes no "
                f"further files; pass replace to get version {current.version}"
            )
            raise ConflictError(msg)
        return _report(workdir, attached, view)
    if not current.files:
        msg = f"{run_id} is a draft without files"
        raise UnprocessableError(msg)
    selection = files
    if selection is None and outdated:
        selection = attached.files or None
    by_path = {f.path: f for f in current.files}
    if selection is None:
        selection = list(by_path)
    unknown = [path for path in selection if path not in by_path]
    if unknown or not selection:
        named = ", ".join(unknown) or "no file"
        msg = f"{run_id} has no file {named}; its files are {', '.join(by_path)}"
        raise UnprocessableError(msg)
    chosen = [by_path[path] for path in dict.fromkeys(selection)]
    return _Plan(current, chosen, attached if outdated else None)


def _report(workdir: Path, attached: AttachedRun, view: IndexView) -> AttachResult:
    state, reason = standing(attached, view)
    present = []
    for path in attached.files:
        rel = f"{run_dir(attached.run.id)}/{path}"
        record = record_rel_for(rel)
        present += [rel, *([record] if (workdir / record).is_dir() else [])]
    return AttachResult(
        attached.run.id,
        attached.run.version,
        [],
        present,
        [],
        state,
        reason or view.note,
    )


def _has_record(workdir: Path, rel: str, file: RunFile) -> bool:
    """Whether the network at `rel` already has a current record."""
    record = resolved_folders(workdir / record_rel_for(rel))
    if record.is_symlink():
        return False
    published = _published_record(file)
    if published is not None and all(
        holds(record / p.path, p) for p in published.files
    ):
        return True
    stamp = read_stamp(record)
    # A linked manifest of a record converted here comes from a workdir rebuild.
    return (
        stamp is not None
        and (stamp.format, stamp.source_sha256) == (RECORD_FORMAT, file.sha256)
        and not (published is not None and (record / MANIFEST_FILE).is_symlink())
    )


def _published_record(file: RunFile) -> RunRecord | None:
    """Return the entry's record of the network, None when this app cannot read it."""
    record = file.record
    return record if record is not None and record.format == RECORD_FORMAT else None


def _missing(workdir: Path, plan: _Plan) -> set[str]:
    """Return the digests of the objects that placing the plan links."""
    if plan.replaced is not None:
        # A replace removes the old files first, also those that would serve again.
        records = [_published_record(f) for f in plan.files]
        parts = [part for record in records if record for part in record.files]
        return {obj.sha256 for obj in [*plan.files, *parts]}
    needed: set[str] = set()
    for file in plan.files:
        rel = f"{run_dir(plan.run.id)}/{file.path}"
        if not holds(resolved_folders(workdir / rel), file):
            needed.add(file.sha256)
        record = _published_record(file)
        if record is not None and not _has_record(workdir, rel, file):
            needed.update(part.sha256 for part in record.files)
    return needed


def _target(project: Project, rel: str) -> Path:
    """Return where to write project path `rel`, vetted by the workdir guard.

    The entry itself is returned, not the target of a link already there.
    """
    resolve_visible(project, rel, must_exist=False, fetch=False)
    return (project_dir(project) / rel).parent.resolve() / PurePosixPath(rel).name


def _named(view: IndexView, held: AttachedRun | None) -> dict[str, int]:
    """Size by digest of the objects the index and the attached entry name.

    The index drops the objects of a version retired long ago.
    """
    assert view.index is not None  # noqa: S101
    own = [] if held is None else held.run.objects()
    return view.index.named() | {obj.sha256: obj.size for obj in own}


def _is_ours(path: Path, named: dict[str, int]) -> bool:
    """Whether `path` is a link to or a copy of one of the objects `named`.

    A link into the store is not enough, since after a rebuild a user's file is one.
    """
    return object_digest(path, named.values()) in named


def _taken(rel: str) -> ConflictError:
    msg = f"{rel} is a file of your own, move it away to attach the run"
    return ConflictError(msg)


def _check_link(project: Project, rel: str, named: dict[str, int]) -> None:
    path = _target(project, rel)
    if os.path.lexists(path) and not _is_ours(path, named):
        raise _taken(rel)


def _check_written(project: Project, rel: str, *ours: str) -> None:
    """Refuse a file at `rel` that holds none of the texts an attach writes."""
    path = _target(project, rel)
    if os.path.lexists(path) and not _holds_text(path, *ours):
        raise _taken(rel)


def _holds_text(path: Path, *texts: str) -> bool:
    """Whether the file at `path` is one of `texts`.

    A guest can write here, so no more is read than the longest text has.
    """
    wanted = {text.encode() for text in texts}
    if path.is_symlink():
        digest = tier_blob_digest(Path(os.path.realpath(path)))
        return digest in {hashlib.sha256(data).hexdigest() for data in wanted}
    try:
        with open_verified(path) as file:
            return file.read(max(map(len, wanted)) + 1) in wanted
    except OSError:
        return False


def _app_record(path: Path, rel: str) -> bool:
    """Whether the record at `path` was converted from the network `rel`."""
    if path.is_symlink():
        return False
    manifest = path / MANIFEST_FILE
    if manifest.is_symlink():
        # After a rebuild it is a link, whose file may have been evicted.
        try:
            store_file(manifest, str(manifest.readlink()))
        except DomainError:
            return False
    stamp = read_stamp(path)
    return stamp is not None and stamp.source_path == rel


def _check_record(
    project: Project, rel: str, published: RunRecord, named: dict[str, int]
) -> None:
    record_rel = record_rel_for(rel)
    record = _target(project, record_rel)
    if os.path.lexists(record) and (record.is_symlink() or not record.is_dir()):
        if not _is_ours(record, named):
            raise _taken(record_rel)
        return
    if not _app_record(record, rel):
        for part in published.files:
            _check_link(project, f"{record_rel}/{part.path}", named)


def _link(project: Project, rel: str, sha256: str, named: dict[str, int]) -> None:
    path = _target(project, rel)
    if _is_ours(path, named):
        path.unlink()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(local_store().local_path(sha256).absolute())
    except (FileExistsError, NotADirectoryError) as exc:
        raise _taken(rel) from exc


def _place_record(
    project: Project, rel: str, published: RunRecord, named: dict[str, int]
) -> None:
    record_rel = record_rel_for(rel)
    record = _target(project, record_rel)
    if _is_ours(record, named):
        record.unlink()
    elif _app_record(record, rel):
        shutil.rmtree(record)
    # The manifest makes the directory a record, so it goes last.
    for part in sorted(published.files, key=lambda p: p.path == MANIFEST_FILE):
        _link(project, f"{record_rel}/{part.path}", part.sha256, named)


def _write(project: Project, rel: str, text: str) -> None:
    path = _target(project, rel)
    if os.path.lexists(path) and _holds_text(path, text):
        return
    staged = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text(text)
        staged.chmod(_READ_ONLY)
        staged.replace(path)
    except (IsADirectoryError, NotADirectoryError, FileExistsError) as exc:
        raise _taken(rel) from exc
    finally:
        staged.unlink(missing_ok=True)


def _remove_attached(
    project: Project, attached: AttachedRun, named: dict[str, int]
) -> None:
    """Remove the files and records an attached entry names.

    A file of the user's own among them stays.
    """
    base = run_dir(attached.run.id)
    for file in attached.run.files:
        rel = f"{base}/{file.path}"
        path = _target(project, rel)
        if _is_ours(path, named):
            path.unlink()
        record = _target(project, record_rel_for(rel))
        if _is_ours(record, named):
            record.unlink()
        elif _app_record(record, rel):
            shutil.rmtree(record)
        elif record.is_dir() and not record.is_symlink():
            _prune(record, named)


def _prune(folder: Path, named: dict[str, int]) -> None:
    for root, _dirs, names in os.walk(folder, topdown=False):
        for name in names:
            path = Path(root) / name
            if _is_ours(path, named):
                path.unlink()
        if not any(Path(root).iterdir()):
            Path(root).rmdir()


def _remove_leftovers(project: Project, plan: _Plan, named: dict[str, int]) -> None:
    """Remove Katalog files the plan does not name, left by an attach cut short."""
    base = run_dir(plan.run.id)
    folder = _target(project, base)
    if folder.is_symlink():
        return
    keep: set[Path] = set()
    for file in plan.files:
        keep.add(folder / file.path)
        if file.record is not None:
            record = folder / record_rel_for(file.path)
            keep.update(record / part.path for part in file.record.files)
    for root, _dirs, names in os.walk(folder, topdown=False):
        for name in names:
            path = Path(root) / name
            if path not in keep and _is_ours(path, named):
                path.unlink()
                parent = path.parent
                while parent != folder and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent


def _place(project: Project, plan: _Plan, view: IndexView) -> AttachResult:
    """Place the plan's files, checking every target before the first change."""
    run = plan.run
    base = run_dir(run.id)
    workdir = project_dir(project)
    workdir.mkdir(parents=True, exist_ok=True)
    entry = yaml.safe_dump(run.model_dump(), sort_keys=False)
    config = yaml.safe_dump(run.config, sort_keys=False)
    config_path = f"{base}/{_CONFIG_FILE}"
    held = attached_run(workdir, run.id)
    named = _named(view, held)
    for file in plan.files:
        rel = f"{base}/{file.path}"
        _check_link(project, rel, named)
        published = _published_record(file)
        if published is not None and not _has_record(workdir, rel, file):
            _check_record(project, rel, published, named)
    # A readable entry is ours, however the app that wrote it dumped it.
    if held is None:
        _check_written(project, f"{base}/{ENTRY_FILE}", entry)
    ours = [config]
    if plan.replaced is not None:
        ours.append(yaml.safe_dump(plan.replaced.run.config, sort_keys=False))
    _check_written(project, config_path, *ours)

    if plan.replaced is not None:
        # Config first, so a cut short removal leaves none to read as the user's.
        _target(project, config_path).unlink(missing_ok=True)
        _target(project, f"{base}/{ENTRY_FILE}").unlink()
        _remove_attached(project, plan.replaced, named)
    elif held is None:
        _remove_leftovers(project, plan, named)

    placed: list[str] = []
    present: list[str] = []
    converting: list[str] = []
    for file in plan.files:
        rel = f"{base}/{file.path}"
        record_rel = record_rel_for(rel)
        # The record goes in first, so no scan finds the network alone and converts it.
        if _has_record(workdir, rel, file):
            present.append(record_rel)
        elif (published := _published_record(file)) is not None:
            _place_record(project, rel, published, named)
            placed.append(record_rel)
        else:
            converting.append(rel)
        if holds(resolved_folders(workdir / rel), file):
            present.append(rel)
        else:
            _link(project, rel, file.sha256, named)
            placed.append(rel)
    _write(project, config_path, config)
    _write(project, f"{base}/{ENTRY_FILE}", entry)
    exclude_records(project)
    return AttachResult(
        run.id, run.version, placed, present, converting, Standing.CURRENT, view.note
    )
