"""The workdir write entry points request a publish, and an upload lands in the tier."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import StorePublishRequest
from pypsa_app.backend.services.projects.workdir import (
    upload_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from tests.support.hubstore import hub_bucket
from tests.support.users import editor_access

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        yield db, project


def _causes() -> list[str]:
    with new_session() as other:
        return [r.cause for r in other.scalars(sa.select(StorePublishRequest)).all()]


def test_a_browser_upload_leaves_a_tier_link_and_a_pending_request(world) -> None:
    db, project = world

    upload_workdir_file(db, editor_access(project), "data/in.csv", [b"ab", b"cd"])

    path = project_dir(project) / "data/in.csv"
    assert path.is_symlink()
    assert path.resolve().is_relative_to(store_dir().resolve())
    assert path.read_bytes() == b"abcd"
    assert _causes() == ["upload"]


def test_an_agent_write_stays_a_regular_file_and_requests_a_publish(world) -> None:
    db, project = world

    write_workdir_file(db, editor_access(project), "notes.txt", "hello")

    path = project_dir(project) / "notes.txt"
    assert not path.is_symlink()
    assert path.read_text() == "hello"
    assert _causes() == ["write"]


def test_a_write_over_a_tier_link_replaces_the_link(world) -> None:
    db, project = world
    upload_workdir_file(db, editor_access(project), "in.csv", [b"old"])

    write_workdir_file(db, editor_access(project), "in.csv", "new")

    path = project_dir(project) / "in.csv"
    assert not path.is_symlink()
    assert path.read_text() == "new"


def test_a_failed_upload_requests_nothing(world) -> None:
    db, project = world

    def chunks():
        yield b"x"
        raise OSError("disk gone")

    with pytest.raises(OSError, match="disk gone"):
        upload_workdir_file(db, editor_access(project), "in.csv", chunks())

    assert _causes() == []
    assert not (project_dir(project) / "in.csv").exists()


def _tier_object(content: bytes) -> tuple[Path, str]:
    digest = hashlib.sha256(content).hexdigest()
    obj = store_dir().resolve() / "objects" / digest[:2] / digest
    obj.parent.mkdir(parents=True, exist_ok=True)
    obj.write_bytes(content)
    return obj, digest


def test_a_failed_re_upload_keeps_the_existing_tier_link(world) -> None:
    db, project = world
    upload_workdir_file(db, editor_access(project), "in.csv", [b"first"])
    path = project_dir(project) / "in.csv"

    def broken():
        yield b"par"
        msg = "connection dropped"
        raise OSError(msg)

    with pytest.raises(OSError, match="dropped"):
        upload_workdir_file(db, editor_access(project), "in.csv", broken())

    assert path.is_symlink()
    assert path.read_bytes() == b"first"
