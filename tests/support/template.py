"""A packed registry-model template tree, pinned and ready to publish."""

from __future__ import annotations

import shutil
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.bucket import require_bucket
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import StoreSnapshot
from pypsa_app.backend.services.projects.source import ensure_source
from pypsa_app.backend.workdir.paths import local_store
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.knowledge import FIXTURE_TREE, pin_model
from tests.support.settings import settings_override

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

MODEL = "fixture-model"
REPOSITORY = "https://example.invalid/x"


def packed(root: Path, model: str = MODEL) -> tuple[Path, str]:
    """A depth-1 checkout of a two-commit repo at `<root>/templates/<model>`."""
    origin = root / "origin"
    origin.mkdir()
    git("init", "-q", "-b", "main", cwd=origin)
    (origin / "Snakefile").write_text("rule all:\n    input: []\n")
    git("add", ".", cwd=origin)
    git("commit", "-q", "-m", "one", cwd=origin)
    (origin / "config").mkdir()
    (origin / "config" / "config.yaml").write_text("run: {}\n")
    git("add", ".", cwd=origin)
    git("commit", "-q", "-m", "two", cwd=origin)
    commit = git("rev-parse", "HEAD", cwd=origin)
    dest = root / "templates" / model
    dest.parent.mkdir(parents=True)
    git("clone", "-q", "--depth", "1", f"file://{origin}", str(dest), cwd=root)
    return dest, commit


def source_state(db: Session, project: Project) -> str | None:
    """The project's `source_state`, re-read from the database."""
    db.refresh(project)
    return project.source_state


def pinned_world(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Pack a tree, pin a manifest to it, serve a store bucket in server mode.

    The knowledge tree is `<root>/knowledge`. Yields the pinned commit.
    """
    _dest, commit = packed(root)
    knowledge = root / "knowledge"
    shutil.copytree(FIXTURE_TREE, knowledge)
    pin_model(knowledge, MODEL, REPOSITORY, commit)
    for _ in hub_bucket(monkeypatch):
        settings_override(
            mode="server",
            app={
                "templates_dir": str(root / "templates"),
                "knowledge_dir": str(knowledge),
                "default_model": MODEL,
            },
        )
        yield commit


def evict_bundles() -> None:
    """Drop every git bundle from the hub's tier, so a fill downloads its own."""
    with new_session() as db:
        for digest in db.scalars(sa.select(StoreSnapshot.bundle_hash).distinct()):
            if digest is not None:
                local_store().local_path(digest).unlink(missing_ok=True)


@contextmanager
def downloads_fail(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Let no bucket download succeed, so a fill fails after it adopted the template."""

    def boom(*_args: object) -> None:
        msg = "bucket down"
        raise RuntimeError(msg)

    evict_bundles()
    store = require_bucket()
    with monkeypatch.context() as patch:
        patch.setattr(store, "download", boom)
        yield


def failed_fill(
    project_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> UnavailableError:
    """Fail one fill after it adopted the template, and return its error."""
    with (
        downloads_fail(monkeypatch),
        pytest.raises(UnavailableError) as refused,
    ):
        ensure_source(project_id)
    return refused.value
