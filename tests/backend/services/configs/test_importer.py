"""The one-time import of a checkout's config file as a config."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Config, Project
from pypsa_app.backend.services.configs import importer
from tests.support.git import git
from tests.support.jobs import run_clone
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from sqlalchemy.orm import Session

DEFAULT = "solving:\n  solver: gurobi\n  threads: 4\ncountries: [DE, FR]\n"
INSTALLED = "solving:\n  solver: highs\n  threads: 4\ncountries: [DE, FR]\nextra: 1\n"


def _checkout(tmp_path: Path, installed: str | None = INSTALLED) -> str:
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    git("init", "-b", "main", cwd=root)
    (root / "config" / "config.default.yaml").write_text(DEFAULT)
    git("add", "-A", cwd=root)
    git("commit", "-m", "init", cwd=root)
    if installed is not None:
        (root / "config" / "config.yaml").write_text(installed)
    return git("rev-parse", "HEAD", cwd=root)


def _project(db: Session, root: Path, sha: str) -> UUID:
    project = add_project(db, add_user(db))
    project.path = str(root)
    project.workflow_sha = sha
    db.commit()
    return project.id


def _configs(project_id: UUID) -> list[Config]:
    with new_session() as db:
        return list(db.scalars(select(Config).where(Config.project_id == project_id)))


def _stamped(project_id: UUID) -> bool:
    with new_session() as db:
        project = db.get(Project, project_id)
        return project is not None and project.config_imported_at is not None


def test_imports_only_the_leaves_that_differ_from_the_default(
    db: Session, tmp_path: Path
) -> None:
    sha = _checkout(tmp_path)
    pid = _project(db, tmp_path / "repo", sha)

    importer.import_checkout_config(pid)

    (config,) = _configs(pid)
    assert config.name == "config"
    assert config.based_on_config_id is None
    assert [(e["path"], e["op"], e.get("value")) for e in config.draft] == [
        ("solving.solver", "set", "highs"),
        ("extra", "set", 1),
    ]
    assert {e["author_kind"] for e in config.draft} == {"import"}
    assert {e["author_id"] for e in config.draft} == {None}
    assert _stamped(pid)


def test_an_absent_file_only_stamps_the_project(db: Session, tmp_path: Path) -> None:
    sha = _checkout(tmp_path, installed=None)
    pid = _project(db, tmp_path / "repo", sha)

    importer.import_checkout_config(pid)

    assert _configs(pid) == []
    assert _stamped(pid)


def test_a_symlink_out_of_the_checkout_is_not_read(db: Session, tmp_path: Path) -> None:
    sha = _checkout(tmp_path, installed=None)
    secret = tmp_path / "secret.yaml"
    secret.write_text("token: hunter2\n")
    (tmp_path / "repo" / "config" / "config.yaml").symlink_to(secret)
    pid = _project(db, tmp_path / "repo", sha)

    importer.import_checkout_config(pid)

    assert _configs(pid) == []
    assert _stamped(pid)


def test_a_name_clash_only_stamps_the_project(db: Session, tmp_path: Path) -> None:
    sha = _checkout(tmp_path)
    pid = _project(db, tmp_path / "repo", sha)
    db.add(Config(project_id=pid, name="config", draft=[], draft_version=0))
    db.commit()

    importer.import_checkout_config(pid)

    assert len(_configs(pid)) == 1
    assert _configs(pid)[0].draft == []
    assert _stamped(pid)


def test_the_import_runs_once(db: Session, tmp_path: Path) -> None:
    sha = _checkout(tmp_path)
    pid = _project(db, tmp_path / "repo", sha)
    importer.import_checkout_config(pid)
    with new_session() as s:
        s.delete(s.scalars(select(Config)).first())
        s.commit()

    importer.import_checkout_config(pid)

    assert _configs(pid) == []


def test_a_clone_imports_the_file_and_survives_an_unreadable_one(
    db: Session, tmp_path: Path
) -> None:
    _checkout(tmp_path)
    repo = tmp_path / "repo"
    git("add", "-A", cwd=repo)
    git("commit", "-m", "installed", cwd=repo)
    good = Project(name="good")
    db.add(good)
    db.commit()

    sha = run_clone(good.id, str(repo), "main")

    assert [c.name for c in _configs(good.id)] == ["config"]

    (repo / "config" / "config.yaml").write_text("a: [unclosed\n")
    git("commit", "-am", "broken", cwd=repo)
    bad = Project(name="bad")
    db.add(bad)
    db.commit()

    assert run_clone(bad.id, str(repo), "main") != sha

    assert _configs(bad.id) == []
    with new_session() as fresh:
        assert fresh.get(Project, bad.id).workflow_sha is not None
