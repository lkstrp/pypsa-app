"""The reference check: the Katalog run a bundle starts from."""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.katalog import attach, publish
from pypsa_app.backend.services.study.checks.reference import (
    check_reference,
    resolve_reference,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.hubstore import private_bucket  # noqa: F401
from tests.support.katalog import (
    FakeKatalog,
    age_copy,
    katalog,  # noqa: F401
    publish_reference,
    write_run,
)
from tests.support.knowledge import FIXTURE_TREE
from tests.support.study import fail_codes
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.study import Verdict

MODEL = "alpha"
# The published run's source commit, the fixture tree's pin.
PIN = "ee7c6d86e475ee17a6af6d49ebf5ba8118b16723"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"app": {"knowledge_dir": str(FIXTURE_TREE), "default_model": MODEL}}


@pytest.fixture(autouse=True)
def _published(
    engine_db: Session,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish_reference(katalog, tmp_path / "v1")


@pytest.fixture
def project(engine_db: Session) -> Project:
    project = add_project(engine_db, add_user(engine_db))
    project.model_id = MODEL
    engine_db.commit()
    return project


@pytest.fixture
def attached(
    engine_db: Session,
    project: Project,
    private_bucket: None,  # noqa: F811
) -> None:
    attach.attach_run(engine_db, editor_access(project), "base")


def _unreachable(katalog: FakeKatalog) -> None:  # noqa: F811
    katalog.stop()
    shutil.rmtree(settings.data_dir_path / "katalog", ignore_errors=True)


def _check(
    project: Project,
    name: str | None = "base",
    *,
    model: str = MODEL,
    sha: str | None = PIN,
    run_dir: str | None = "mine/",
) -> Verdict:
    reference = resolve_reference(name, model, project_dir(project))
    return check_reference(reference, name=name, workflow_sha=sha, run_dir=run_dir)


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


@pytest.mark.usefixtures("attached")
def test_an_attached_reference_passes_without_the_katalog(
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    _unreachable(katalog)

    verdict = _check(project)

    assert not verdict.failed, verdict.fail_lines()
    assert _codes(verdict, "pass") == ["reference-resolved"]
    assert _codes(verdict, "warn") + _codes(verdict, "skip") == []
    held = resolve_reference("base", MODEL, project_dir(project))
    assert held.run.config == {"foresight": "myopic"}


def test_a_bundle_without_a_reference_has_nothing_to_resolve(project: Project) -> None:
    assert resolve_reference(None, MODEL, project_dir(project)) is None
    assert _check(project, None, run_dir="base/").findings == []


def test_a_listed_run_that_is_not_in_the_project_fails(project: Project) -> None:
    verdict = _check(project)

    assert fail_codes(verdict) == ["reference-not-attached"]
    assert "attach_run" in verdict.fail_lines()


@pytest.mark.parametrize(
    ("name", "model", "words"),
    [("nope", MODEL, "does not list"), ("base", "beta", "model 'alpha'")],
    ids=["unlisted", "other-model"],
)
def test_an_unknown_reference_fails(
    project: Project, name: str, model: str, words: str
) -> None:
    verdict = _check(project, name, model=model)

    assert fail_codes(verdict) == ["reference-unknown"]
    assert words in verdict.fail_lines()


def test_with_nothing_readable_the_reference_is_neither_passed_nor_failed(
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    _unreachable(katalog)

    verdict = _check(project)

    assert (verdict.failed, verdict.passed) == (False, False)
    assert [f.level for f in verdict.findings] == ["unchecked"]
    [finding] = verdict.findings
    assert finding.code == "reference-unchecked"
    assert finding.msg.startswith("reference 'base' could not be checked: ")


@pytest.mark.usefixtures("attached")
def test_an_outdated_attached_version_warns_with_the_reason(
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
) -> None:
    newer = write_run(tmp_path / "v2", "base", version=2, model=MODEL, provides=[])
    katalog.publish(newer, reason="solved again")
    age_copy(settings.data_dir_path)

    verdict = _check(project)

    assert not verdict.failed, verdict.fail_lines()
    [warning] = [f for f in verdict.findings if f.level == "warn"]
    assert warning.code == "reference-outdated"
    assert "solved again" in warning.msg


@pytest.mark.usefixtures("attached")
def test_an_edited_attached_config_warns_until_attached_again(
    engine_db: Session, project: Project
) -> None:
    entry = project_dir(project) / "katalog/base/entry.yaml"
    text = entry.read_text()
    edited = text.replace("foresight: myopic\nfiles", "foresight: perfect\nfiles")
    entry.unlink()
    entry.write_text(edited)
    assert edited != text

    verdict = _check(project)

    assert _codes(verdict, "warn") == ["reference-edited"]

    attach.attach_run(engine_db, editor_access(project), "base")

    assert _codes(_check(project), "warn") == []


@pytest.mark.usefixtures("attached")
def test_a_withdrawn_attached_version_warns_with_the_reason(
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    katalog.withdraw("base", "wrong costs")
    age_copy(settings.data_dir_path)

    verdict = _check(project)

    assert not verdict.failed, verdict.fail_lines()
    [warning] = [f for f in verdict.findings if f.level == "warn"]
    assert warning.code == "reference-withdrawn"
    assert "wrong costs" in warning.msg


@pytest.mark.usefixtures("attached")
def test_an_attached_version_the_katalog_does_not_list_warns(
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    index = json.loads(katalog.bucket.get_bytes(publish.INDEX_KEY))
    katalog.serve_index(json.dumps(index | {"runs": []}).encode())
    age_copy(settings.data_dir_path)

    verdict = _check(project)

    assert not verdict.failed, verdict.fail_lines()
    [warning] = [f for f in verdict.findings if f.level == "warn"]
    assert warning.code == "reference-unlisted"
    assert "does not list version 1 of base" in warning.msg


@pytest.mark.usefixtures("attached")
def test_a_reference_solved_at_another_commit_warns(project: Project) -> None:
    verdict = _check(project, sha="0" * 40)

    assert not verdict.failed
    assert _codes(verdict, "warn") == ["reference-pin-mismatch"]


@pytest.mark.usefixtures("attached")
def test_a_run_may_not_write_to_the_references_folder(project: Project) -> None:
    assert fail_codes(_check(project, run_dir="base/")) == ["run-name-taken"]
    assert not _check(project, run_dir="").failed
