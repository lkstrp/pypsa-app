"""A registered project and what a transfer fetched for one of its runs."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import sqlalchemy as sa

from pypsa_app.backend.models import Project, RunStatus, RunTransfer, User, utcnow
from pypsa_app.backend.workdir.paths import project_dir, write_project_identity
from runner import Fetched, Item, Rules, Sent
from tests.support.agent_monitors import add_run
from tests.support.git import clone_seeded, git

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run

_MTIME_NS = 1_700_000_000 * 10**9


def folder_project(
    db: Session, root: Path, files: Mapping[str, str]
) -> tuple[User, Project, Path]:
    """A project registered on a fresh checkout of `files`."""
    user = db.scalars(sa.select(User)).one()
    project = Project(name="Study", path=str(root / "checkout"))
    project.workflow_sha = "a" * 40
    db.add(project)
    db.commit()
    wd = clone_seeded(project, root, files)
    git("config", "user.name", "Ada", cwd=wd)
    write_project_identity(project)
    return user, project, wd


def folder_run(db: Session, project: Project, user: User, **fields) -> Run:
    run = add_run(
        db,
        project=project,
        status=fields.pop("status", RunStatus.RUNNING),
        user_id=user.id,
        started_at=utcnow(),
        **fields,
    )
    run.transfer = RunTransfer.RSYNC
    db.commit()
    return run


def file_item(path: str, text: str) -> Item:
    digest = hashlib.sha256(text.encode()).hexdigest()
    return Item(path, "file", digest, None, 0o644, _MTIME_NS, None)


def link_item(path: str, target: str) -> Item:
    return Item(path, "link", None, target, 0o777, _MTIME_NS, None)


def run_dir(wd: Path, run_id: uuid.UUID) -> Path:
    """The transfer's folder of a run."""
    return wd / ".pypsa-app" / "runs" / str(run_id)


def fetched_of(
    project: Project,
    run_id: uuid.UUID,
    *,
    base: Mapping[str, str] | None = None,
    run: Mapping[str, str],
    links: Mapping[str, str] | None = None,
    outside: int = 0,
    cleared: Sequence[str] = (),
) -> Fetched:
    """Stage the files `run` as fetched, `base` being what was sent."""
    staging = run_dir(project_dir(project), run_id) / "incoming"
    staging.mkdir(parents=True, exist_ok=True)
    items = {}
    for path, text in run.items():
        staged = staging / path
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text(text)
        items[path] = file_item(path, text)
    for path, target in (links or {}).items():
        items[path] = link_item(path, target)
    sent = {path: file_item(path, text) for path, text in (base or {}).items()}
    rules = Rules((), (), ())
    return Fetched(items, staging, Sent(sent, {}, rules), outside, list(cleared))
