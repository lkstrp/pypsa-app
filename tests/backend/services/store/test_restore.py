"""A database put back from a copy finds its files in the bucket, at the defaults."""

from __future__ import annotations

import hashlib
import shutil
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select, update

from pypsa_app.backend.models import StoreSnapshot
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store import apply_retention, collect
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from tests.support.db_copy import copy_database, restore_database
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket
    from pypsa_app.backend.models import Project

DAY = timedelta(days=1)


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    for bucket in hub_bucket(monkeypatch):
        yield db, project, bucket


def _write_state(project: Project, name: str) -> str:
    """Commit a config and write two untracked files for `name`, returning HEAD."""
    root = project_dir(project)
    put_file(project, "config.yaml", f"state: {name}\n".encode())
    git("add", "config.yaml", cwd=root)
    git("commit", "-qm", name, cwd=root)
    put_file(project, "notes.txt", f"notes of {name}".encode())
    put_file(project, "results/net.nc", f"network of {name}".encode() * 100)
    return git("rev-parse", "HEAD", cwd=root)


def _keys(bucket: Bucket) -> set[str]:
    return {o.key for o in bucket.list_objects("")}


def test_a_restored_database_rebuilds_the_project_as_it_was(world) -> None:
    db, project, bucket = world
    root = project_dir(project)
    shutil.rmtree(root / ".git", ignore_errors=True)
    git("init", "-q", "-b", "main", cwd=root)
    head = _write_state(project, "backup")
    assert hub.publish_project(project.id).version == 1
    db.execute(update(StoreSnapshot).values(created_at=utcnow() - 60 * DAY))
    db.commit()
    backup = copy_database(db)

    for n in range(11):
        _write_state(project, f"later-{n}")
        assert hub.publish_project(project.id, cause="run").version == n + 2
    for day in range(15):
        apply_retention(db, utcnow() + day * DAY)
        collect(db, bucket, utcnow() + day * DAY)

    restore_database(db, backup)
    shutil.rmtree(root)
    shutil.rmtree(store_dir(), ignore_errors=True)

    assert hub.ensure_current(project.id, eager=True) is not None
    assert (root / "config.yaml").read_bytes() == b"state: backup\n"
    assert (root / "notes.txt").read_bytes() == b"notes of backup"
    assert (root / "results/net.nc").is_symlink()
    assert (root / "results/net.nc").read_bytes() == b"network of backup" * 100
    assert git("rev-parse", "HEAD", cwd=root) == head


def test_a_file_without_a_name_goes_after_a_week(world) -> None:
    db, _project, bucket = world
    key = f"objects/{hashlib.sha256(b'orphan').hexdigest()}"
    bucket.put_bytes(key, b"orphan")
    found = utcnow()

    collect(db, bucket, found)
    collect(db, bucket, found + 6 * DAY)
    assert _keys(bucket) == {key}

    collect(db, bucket, found + 8 * DAY)
    assert _keys(bucket) == set()


def test_an_empty_database_leaves_every_file_for_six_days(world) -> None:
    db, project, bucket = world
    empty = copy_database(db)
    put_file(project, "notes.txt", b"notes")
    assert hub.publish_project(project.id).version == 1
    collect(db, bucket, utcnow())
    files = _keys(bucket)
    assert files

    restore_database(db, empty)
    assert db.scalars(select(StoreSnapshot)).all() == []
    lost = utcnow()
    for day in range(7):
        collect(db, bucket, lost + day * DAY)

    assert _keys(bucket) == files
