"""Workflow edits left over from earlier work, listed, recorded and reverted."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    RunStatus,
    Study,
    User,
    UserRole,
)
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.local import register_project_dir
from pypsa_app.backend.services.study import leftovers
from pypsa_app.backend.workdir import history
from tests.support.agent_monitors import add_run
from tests.support.git import clone_seeded, git
from tests.support.gitstate import git_state
from tests.support.settings import data_dir_apart
from tests.support.study import study_for

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

FILES = {
    "Snakefile": "rule all:\n",
    "config.yaml": "a: 1\n",
    "scripts/solve.py": "x = 1\n",
    "rules/build.smk": "rule b:\n",
}


@pytest.fixture
def settings_overrides(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    return {"app": data_dir_apart(tmp_path_factory)}


class _Chat:
    """A session with an open study on a project whose checkout holds `FILES`."""

    def __init__(self, db: Session, tmp_path: Path, *, registered: bool) -> None:
        self.db = db
        self.user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.MEMBER)
        db.add(self.user)
        db.commit()
        if registered:
            self.wd = tmp_path / "checkout"
            self.wd.mkdir()
            git("init", "-q", "-b", "main", cwd=self.wd)
            for name, text in FILES.items():
                self.write(name, text)
            git("add", ".", cwd=self.wd)
            git("commit", "-q", "-m", "init", cwd=self.wd)
            self.project = register_project_dir(db, self.wd, self.user)
        else:
            self.project = Project(name="p", workflow_url="https://example.invalid/w")
            self.project.members.append(
                ProjectMember(user=self.user, role=ProjectRole.OWNER)
            )
            db.add(self.project)
            db.commit()
            self.wd = clone_seeded(self.project, tmp_path, {"config.yaml": "a: 1\n"})
            for name, text in FILES.items():
                self.write(name, text)
            git("add", ".", cwd=self.wd)
            git("commit", "-q", "-m", "workflow", cwd=self.wd)
            self.project.workflow_sha = git("rev-parse", "HEAD", cwd=self.wd)
        self.session = AgentSession(user_id=self.user.id, project_id=self.project.id)
        db.add(self.session)
        db.commit()
        self.access = Access(self.user, self.project, ProjectRole.OWNER)
        self.opened = study_for(db, self.session)

    def write(self, name: str, text: str) -> None:
        (self.wd / name).parent.mkdir(parents=True, exist_ok=True)
        (self.wd / name).write_text(text)

    def study(self) -> Study:
        self.db.refresh(self.opened)
        return self.opened

    def record(self) -> list[str] | None:
        asyncio.run(leftovers.record_leftovers(self.db, self.access, self.session))
        return self.study().leftover_edits


@pytest.fixture
def app_owned(engine_db: Session, tmp_path: Path) -> _Chat:
    return _Chat(engine_db, tmp_path, registered=False)


@pytest.fixture
def registered(engine_db: Session, tmp_path: Path) -> _Chat:
    return _Chat(engine_db, tmp_path, registered=True)


def test_a_committed_edit_in_an_app_owned_project_is_listed(app_owned: _Chat) -> None:
    app_owned.write("scripts/solve.py", "x = 2\n")
    commit_pending(app_owned.project.id, user_id=app_owned.user.id)

    assert app_owned.record() == ["scripts/solve.py"]


def test_new_code_and_changed_or_deleted_files_count_and_outputs_do_not(
    app_owned: _Chat,
) -> None:
    (app_owned.wd / "rules/build.smk").unlink()
    app_owned.write("config.yaml", "a: 2\n")
    for new in (
        "scripts/new.py",
        "rules/new.smk",
        "rules/sub/Snakefile",
        "scripts/notes.md",
        "config/mine.yaml",
        "results/out.py",
        "runs/r/scripts/a.py",
        "helper.py",
    ):
        app_owned.write(new, "y\n")

    assert app_owned.record() == [
        "config.yaml",
        "rules/build.smk",
        "rules/new.smk",
        "rules/sub/Snakefile",
        "scripts/new.py",
    ]


def test_an_untouched_checkout_records_an_empty_list(app_owned: _Chat) -> None:
    assert app_owned.record() == []


def _pointer(content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest()
    return (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{digest}\nsize {len(content)}\n"
    )


def test_files_only_a_content_filter_changed_are_not_listed(
    registered: _Chat,
) -> None:
    for name in ("data/crlf.csv", "data/crlf-edited.csv"):
        registered.write(name, "a,b\n1,2\n")
    for name in ("data/lfs.bin", "data/lfs-edited.bin"):
        registered.write(name, _pointer(b"big"))
    git("add", ".", cwd=registered.wd)
    git("commit", "-q", "-m", "data", cwd=registered.wd)
    # What a checkout with `eol=crlf` and `filter=lfs` leaves on disk.
    (registered.wd / "data/crlf.csv").write_bytes(b"a,b\r\n1,2\r\n")
    (registered.wd / "data/crlf-edited.csv").write_bytes(b"a,b\r\n1,3\r\n")
    (registered.wd / "data/lfs.bin").write_bytes(b"big")
    (registered.wd / "data/lfs-edited.bin").write_bytes(b"new")
    registered.write("scripts/empty.py", "")

    assert registered.record() == [
        "data/crlf-edited.csv",
        "data/lfs-edited.bin",
        "scripts/empty.py",
    ]


def test_a_second_call_keeps_the_first_list(app_owned: _Chat) -> None:
    app_owned.record()
    app_owned.write("scripts/solve.py", "x = 2\n")

    assert app_owned.record() == []


def test_a_missing_baseline_leaves_the_list_null_and_warns(
    app_owned: _Chat, caplog: pytest.LogCaptureFixture
) -> None:
    app_owned.project.workflow_sha = None
    app_owned.db.commit()

    assert app_owned.record() is None
    assert [r.levelname for r in caplog.records if r.name == leftovers.__name__] == [
        "WARNING"
    ]


def test_a_failed_recording_leaves_the_list_null(app_owned: _Chat) -> None:
    app_owned.project.workflow_sha = "f" * 40
    app_owned.db.commit()

    assert app_owned.record() is None


def test_only_the_first_arrival_lists_edits(app_owned: _Chat) -> None:
    baseline = app_owned.project.workflow_sha
    app_owned.project.workflow_sha = "f" * 40
    app_owned.db.commit()
    app_owned.record()
    app_owned.project.workflow_sha = baseline
    app_owned.write("scripts/solve.py", "x = 2\n")
    app_owned.db.commit()

    assert app_owned.record() is None


def test_an_uncommitted_edit_in_a_checkout_is_reverted_without_touching_git(
    registered: _Chat,
) -> None:
    registered.write("scripts/solve.py", "x = 2\n")
    registered.write("scripts/new.py", "y\n")
    assert registered.record() == ["scripts/new.py", "scripts/solve.py"]
    before = git_state(registered.wd)
    index = git("ls-files", "--stage", cwd=registered.wd)

    restored = leftovers.revert_leftovers(
        registered.db,
        registered.access,
        registered.session,
        ["scripts/new.py", "scripts/solve.py"],
        turn_id=uuid.uuid4(),
    )

    assert (restored.restored, restored.kept) == (2, [])
    assert (registered.wd / "scripts/solve.py").read_text() == "x = 1\n"
    assert not (registered.wd / "scripts/new.py").exists()
    after = git_state(registered.wd)
    assert (after["head"], after["branch"]) == (before["head"], before["branch"])
    assert git("ls-files", "--stage", cwd=registered.wd) == index
    # The revert's own commit sits on top of the saved state.
    saved = f"{history.tip(registered.project)}~1"
    assert git("show", f"{saved}:scripts/solve.py", cwd=registered.wd) == "x = 2"
    assert git("show", f"{saved}:scripts/new.py", cwd=registered.wd) == "y"
    assert registered.study().leftover_edits == []


def test_an_edit_committed_since_the_study_opened_is_no_leftover(
    registered: _Chat,
) -> None:
    registered.opened.workflow_base = git("rev-parse", "HEAD", cwd=registered.wd)
    registered.db.commit()
    registered.write("scripts/solve.py", "x = 2\n")
    git("commit", "-q", "-am", "edit", cwd=registered.wd)

    assert registered.record() == []


def test_a_reverted_deletion_under_an_ignored_folder_is_in_the_history(
    app_owned: _Chat,
) -> None:
    app_owned.write(".gitignore", "data/\n")
    app_owned.write("data/a.csv", "1\n")
    git("add", "-f", ".gitignore", "data/a.csv", cwd=app_owned.wd)
    git("commit", "-q", "-m", "data", cwd=app_owned.wd)
    app_owned.project.workflow_sha = git("rev-parse", "HEAD", cwd=app_owned.wd)
    app_owned.db.commit()
    (app_owned.wd / "data/a.csv").unlink()
    assert app_owned.record() == ["data/a.csv"]

    leftovers.revert_leftovers(
        app_owned.db,
        app_owned.access,
        app_owned.session,
        ["data/a.csv"],
        turn_id=uuid.uuid4(),
    )

    assert (app_owned.wd / "data/a.csv").read_text() == "1\n"
    assert leftovers.workflow_edits(app_owned.project) == []


def test_a_revert_keeps_an_lfs_file_whose_content_git_does_not_hold(
    registered: _Chat,
) -> None:
    registered.write("data/a.bin", _pointer(b"big"))
    git("add", ".", cwd=registered.wd)
    git("commit", "-q", "-m", "data", cwd=registered.wd)
    registered.write("data/a.bin", "new")
    registered.write("scripts/solve.py", "x = 2\n")
    paths = registered.record()
    assert paths == ["data/a.bin", "scripts/solve.py"]

    restored = leftovers.revert_leftovers(
        registered.db,
        registered.access,
        registered.session,
        paths,
        turn_id=uuid.uuid4(),
    )

    assert (restored.restored, restored.kept) == (1, ["data/a.bin"])
    assert (registered.wd / "data/a.bin").read_text() == "new"
    assert registered.study().leftover_edits == ["data/a.bin"]


def test_a_deleted_snakefile_is_restored_by_a_revert(registered: _Chat) -> None:
    (registered.wd / "Snakefile").unlink()
    assert registered.record() == ["Snakefile"]

    leftovers.revert_leftovers(
        registered.db,
        registered.access,
        registered.session,
        ["Snakefile"],
        turn_id=uuid.uuid4(),
    )

    assert (registered.wd / "Snakefile").read_text() == FILES["Snakefile"]


def test_a_revert_takes_only_the_named_paths(app_owned: _Chat) -> None:
    app_owned.write("scripts/solve.py", "x = 2\n")
    app_owned.write("config.yaml", "a: 2\n")
    app_owned.record()

    leftovers.revert_leftovers(
        app_owned.db,
        app_owned.access,
        app_owned.session,
        ["config.yaml"],
        turn_id=uuid.uuid4(),
    )

    assert (app_owned.wd / "config.yaml").read_text() == "a: 1\n"
    assert (app_owned.wd / "scripts/solve.py").read_text() == "x = 2\n"
    assert app_owned.study().leftover_edits == ["scripts/solve.py"]


def test_an_unlisted_path_is_refused(app_owned: _Chat) -> None:
    app_owned.write("scripts/solve.py", "x = 2\n")
    app_owned.record()
    app_owned.write("config.yaml", "a: 2\n")

    with pytest.raises(UnprocessableError, match=r"config\.yaml"):
        leftovers.revert_leftovers(
            app_owned.db,
            app_owned.access,
            app_owned.session,
            ["config.yaml"],
            turn_id=uuid.uuid4(),
        )
    assert (app_owned.wd / "config.yaml").read_text() == "a: 2\n"


def test_a_revert_is_refused_during_a_live_run(app_owned: _Chat) -> None:
    app_owned.write("scripts/solve.py", "x = 2\n")
    app_owned.record()
    add_run(app_owned.db, project=app_owned.project, status=RunStatus.RUNNING)

    with pytest.raises(ConflictError):
        leftovers.revert_leftovers(
            app_owned.db,
            app_owned.access,
            app_owned.session,
            ["scripts/solve.py"],
            turn_id=uuid.uuid4(),
        )
    assert (app_owned.wd / "scripts/solve.py").read_text() == "x = 2\n"
