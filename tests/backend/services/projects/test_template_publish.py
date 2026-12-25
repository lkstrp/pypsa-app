"""Publishing a registry model's packed tree as its pinned template."""

from __future__ import annotations

import shutil
import threading
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import (
    Project,
    StoreSnapshot,
    WorkflowTemplate,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.services.projects import template_publish as tpl
from pypsa_app.backend.services.projects.listing import (
    list_all_projects_page,
    list_projects_page,
)
from pypsa_app.backend.services.projects.publish import materialise_all
from pypsa_app.backend.services.projects.template import (
    published_template,
    template_has_path,
    template_holder_ids,
)
from pypsa_app.backend.services.store import apply_retention
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.knowledge import pin_model
from tests.support.template import MODEL, REPOSITORY, pinned_world
from tests.support.users import admin_user

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

PAGE = FilteredListParams(sort_by="name", sort_dir="asc")


@pytest.fixture
def world(
    engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, str]]:
    for commit in pinned_world(tmp_path, monkeypatch):
        yield engine_db, commit


def _templates(db: Session) -> list[WorkflowTemplate]:
    db.expire_all()
    return list(db.scalars(sa.select(WorkflowTemplate)))


def test_a_missing_template_is_published_from_the_packed_tree(world) -> None:
    db, commit = world

    template = tpl.publish_template(MODEL)

    assert template is not None
    assert (template.model_id, template.commit, template.version) == (MODEL, commit, 1)
    holder = db.get(Project, template.project_id)
    assert holder.name == f"template:{MODEL}@{commit[:12]}"
    assert holder.instance_visible is False
    assert holder.path is None
    snap = db.scalar(
        sa.select(StoreSnapshot).where(StoreSnapshot.project_id == holder.id)
    )
    assert snap.cause.value == "template"
    assert snap.git_sha == commit
    assert published_template(db, MODEL, commit) is not None
    assert not project_dir(holder).exists()


def test_a_second_call_leaves_the_template_alone(world) -> None:
    db, _commit = world
    first = tpl.publish_template(MODEL)

    second = tpl.publish_template(MODEL)

    assert second.id == first.id
    assert second.version == first.version
    assert db.scalar(sa.select(sa.func.count(StoreSnapshot.id))) == 1


def test_a_missing_packed_dir_gives_none(world, tmp_path: Path) -> None:
    db, _commit = world
    shutil.rmtree(tmp_path / "templates" / MODEL)

    assert tpl.publish_template(MODEL) is None
    assert _templates(db) == []


def test_a_commit_mismatch_names_both_shas_and_writes_nothing(
    world, tmp_path: Path
) -> None:
    db, commit = world
    other = "f" * 40
    pin_model(tmp_path / "knowledge", MODEL, REPOSITORY, other)

    with pytest.raises(ConflictError) as caught:
        tpl.publish_template(MODEL)

    assert commit in str(caught.value)
    assert other in str(caught.value)
    assert _templates(db) == []
    assert db.scalar(sa.select(sa.func.count(Project.id))) == 0


def test_an_unreadable_packed_head_is_not_reported_as_a_mismatch(
    world, tmp_path: Path
) -> None:
    db, _commit = world
    shutil.rmtree(tmp_path / "templates" / MODEL / ".git")

    with pytest.raises(ConflictError, match="cannot be read") as caught:
        tpl.publish_template(MODEL)

    assert "None" not in str(caught.value)
    assert _templates(db) == []


def test_concurrent_publishes_make_one_template_and_one_snapshot(world) -> None:
    db, _commit = world
    results: list[object] = []
    errors: list[BaseException] = []

    def go() -> None:
        try:
            results.append(tpl.publish_template(MODEL))
        except BaseException as exc:  # noqa: BLE001 - kept for the assert after join
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len({r.id for r in results}) == 1
    assert len(_templates(db)) == 1
    assert db.scalar(sa.select(sa.func.count(StoreSnapshot.id))) == 1


def test_the_template_snapshot_is_pinned_and_survives_retention(world) -> None:
    db, _commit = world
    template = tpl.publish_template(MODEL)
    db.execute(
        sa.update(StoreSnapshot).values(created_at=utcnow() - timedelta(days=3650))
    )
    db.commit()

    apply_retention(db, utcnow())

    snap = db.scalar(
        sa.select(StoreSnapshot).where(StoreSnapshot.project_id == template.project_id)
    )
    assert snap is not None
    assert snap.pinned is True


def test_the_holder_is_in_no_listing(world) -> None:
    db, _commit = world
    tpl.publish_template(MODEL)
    admin = admin_user(db)

    assert list_all_projects_page(db, PAGE).data == []
    assert list_projects_page(db, admin, PAGE).data == []
    holder_ids = set(db.scalars(template_holder_ids()))
    assert len(holder_ids) == 1
    assert materialise_all() == 0


def test_template_has_path(world) -> None:
    db, _commit = world
    template = tpl.publish_template(MODEL)

    assert template_has_path(db, template, "Snakefile")
    assert template_has_path(db, template, "config")
    assert template_has_path(db, template, "config/config.yaml")
    assert not template_has_path(db, template, "conf")
    assert not template_has_path(db, template, "absent/file")


def test_publish_templates_logs_a_failing_model_and_goes_on(
    world, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, _commit = world
    # Published before `MODEL`, and packed at another commit than its pin.
    pin_model(tmp_path / "knowledge", "bad", REPOSITORY, "f" * 40)
    templates = tmp_path / "templates"
    shutil.copytree(templates / MODEL, templates / "bad")

    tpl.publish_templates()

    assert len(_templates(db)) == 1
    assert "Publishing the template of bad failed" in caplog.text
