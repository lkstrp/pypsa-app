"""The study row's lifecycle: opened on the first write, closed on a result run."""

from __future__ import annotations

import logging
import shutil
import subprocess
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import AgentSession, Study, StudyRun, utcnow
from pypsa_app.backend.services.study.lifecycle import (
    mark_closed,
    open_study,
    open_study_of,
    prior_run_ids,
)
from tests.support.agent_monitors import add_session
from tests.support.git import git
from tests.support.study import local_git_repo, registered_project, study_run
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


def _session(db: Session) -> AgentSession:
    user = add_user(db)
    session = AgentSession(user_id=user.id, project_id=add_project(db, user).id)
    db.add(session)
    db.commit()
    return session


def _count(db: Session, session: AgentSession) -> int:
    return db.scalar(
        select(func.count()).select_from(Study).where(Study.session_id == session.id)
    )


def test_open_study_creates_the_row_once_and_returns_it_after(db: Session) -> None:
    session = _session(db)

    first = open_study(db, session)
    second = open_study(db, session)

    assert second is first
    assert first.session_id == session.id
    assert first.project_id == session.project_id
    assert first.closed_at is None
    assert first.specs == {}
    assert first.bundle is None
    assert _count(db, session) == 1
    assert open_study_of(db, session.id) is first


def test_a_closed_study_is_history_and_a_new_open_row_follows(db: Session) -> None:
    session = _session(db)
    old = open_study(db, session)
    run_id = uuid.uuid4()

    mark_closed(db, old, run_id)

    assert old.closed_at is not None
    assert old.result_run_id == run_id
    assert open_study_of(db, session.id) is None

    fresh = open_study(db, session)
    fresh.created_at = old.created_at + timedelta(seconds=1)
    db.flush()

    assert fresh.id != old.id
    assert _count(db, session) == 2
    assert open_study_of(db, session.id) is fresh


def test_studies_of_other_sessions_stay_apart(db: Session) -> None:
    mine, other = _session(db), _session(db)
    open_study(db, other)

    assert open_study_of(db, mine.id) is None
    assert open_study(db, mine).session_id == mine.id


def test_prior_run_ids_follow_submission_order(db: Session) -> None:
    session = _session(db)
    study = open_study(db, session)
    db.commit()
    runs = [study_run(db, study=study) for _ in range(3)]
    now = utcnow()
    # Submitted in reverse of the insertion order.
    for offset, run in zip((1, 2, 3), runs, strict=True):
        row = db.get(StudyRun, run.id)
        row.submitted_at = now - timedelta(minutes=offset)
    db.commit()

    assert prior_run_ids(db, study.id) == [run.id for run in reversed(runs)]
    assert prior_run_ids(db, uuid.uuid4()) == []


def _registered_session(db: Session, repo: Path) -> AgentSession:
    """A session on a folder the user registered, at `repo`."""
    user = add_user(db)
    return add_session(db, user, registered_project(db, user, repo))


def test_a_study_keeps_the_head_it_opened_on(db: Session, tmp_path: Path) -> None:
    repo = local_git_repo(tmp_path)
    session = _registered_session(db, repo)
    opened_on = git("rev-parse", "HEAD", cwd=repo)

    open_study(db, session)
    git("commit", "-q", "--allow-empty", "-m", "later", cwd=repo)
    study = open_study(db, session)

    assert study.workflow_base == opened_on


def test_a_checkout_without_a_snakefile_still_records_its_head(
    db: Session, tmp_path: Path
) -> None:
    repo = local_git_repo(tmp_path)
    (repo / "Snakefile").unlink()

    study = open_study(db, _registered_session(db, repo))

    assert study.workflow_base == git("rev-parse", "HEAD", cwd=repo)


def test_a_study_of_a_folder_without_git_has_no_base_and_no_warning(
    db: Session, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "Snakefile").write_text("rule all:\n")

    with caplog.at_level(logging.WARNING):
        study = open_study(db, _registered_session(db, tmp_path))

    assert study.workflow_base is None
    assert "workflow base" not in caplog.text


def test_a_study_of_an_app_owned_project_records_no_base(db: Session) -> None:
    assert open_study(db, _session(db)).workflow_base is None


def test_a_study_opens_without_a_base_when_head_cannot_be_read(
    db: Session, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = local_git_repo(tmp_path)
    session = _registered_session(db, repo)
    shutil.rmtree(repo / ".git" / "refs")

    with caplog.at_level(logging.WARNING):
        study = open_study(db, session)

    assert study.workflow_base is None
    assert "git state could not be read" in caplog.text


def test_a_failing_git_stores_no_study_so_that_a_retry_records_the_base(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _registered_session(db, local_git_repo(tmp_path))

    def timing_out(argv: list[str], *, timeout: float | None, **_: object) -> None:
        assert timeout is not None
        raise subprocess.TimeoutExpired(argv, timeout)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", timing_out)
        with pytest.raises(UnavailableError):
            open_study(db, session)

    assert open_study_of(db, session.id) is None
    assert open_study(db, session).workflow_base is not None
