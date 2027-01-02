"""The study gate: one verdict over the draft, the specs and the workflow checkout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Study,
    StudyRun,
    User,
)
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.katalog import attach
from pypsa_app.backend.services.study import edit
from pypsa_app.backend.services.study.gate import gate
from tests.support.hubstore import private_bucket  # noqa: F401
from tests.support.katalog import FakeKatalog, katalog, publish_reference  # noqa: F401
from tests.support.knowledge import FIXTURE_TREE
from tests.support.study import (
    CHANGE_KEY,
    CORE_SPECS,
    FIXTURE_URL,
    GOOD_SPECS,
    bundle_doc,
    fail_codes,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
    study_run,
)
from tests.support.users import editor_access
from tests.support.yaml_bombs import YAML_BOMBS, schema_bomb

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.study import Verdict

SCHEMA = {
    "type": "object",
    "properties": {
        "renewable": {
            "type": "object",
            "properties": {
                "onwind": {
                    "type": "object",
                    "properties": {"capacity_per_sqkm": {"type": "number"}},
                }
            },
        }
    },
}
SPECS_CITATION = {"book": "specs", "card": "extraction"}


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "app": {"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"},
    }


def _study(
    db: Session,
    tmp_path: Path,
    bundle: dict[str, Any] | None,
    *,
    workflow_url: str | None = None,
    specs: dict[str, Any] | None = None,
) -> tuple[Project, Study]:
    """A study with `specs` and `bundle` on a registered project; the workflow is
    the profiled alpha one unless a `workflow_url` says otherwise."""
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    if workflow_url is None:
        project = registered_project(db, user, repo)
    else:
        project = registered_project(db, user, repo, workflow_url=workflow_url)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(
        db, study_for(db, session), GOOD_SPECS if specs is None else specs
    )
    study.bundle = bundle
    db.commit()
    return project, study


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_a_bundle_citing_a_settled_specs_key_passes_unprofiled_with_citations_skipped(
    db: Session, tmp_path: Path
) -> None:
    bundle = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    project, study = _study(
        db, tmp_path, bundle, workflow_url=FIXTURE_URL, specs=CORE_SPECS
    )

    gated = gate(db, study, project)

    assert gated.profile is None
    assert gated.bundle is not None
    assert not gated.verdict.failed, gated.verdict.fail_lines()
    assert "citation-skip" in _codes(gated.verdict, "skip")


def test_a_profiled_project_passes_a_cited_carrier_at_l1(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())

    gated = gate(db, study, project)

    assert gated.profile is not None
    assert not gated.verdict.failed, gated.verdict.fail_lines()
    assert "lever-match" in _codes(gated.verdict, "pass")


def test_a_reference_is_resolved_and_handed_on(
    db: Session,
    tmp_path: Path,
    katalog: FakeKatalog,  # noqa: F811
    private_bucket: None,  # noqa: F811
) -> None:
    publish_reference(katalog, tmp_path / "katalog")
    project, study = _study(db, tmp_path, bundle_doc(reference="base"))

    missing = gate(db, study, project)
    attach.attach_run(db, editor_access(project), "base")
    held = gate(db, study, project)

    assert fail_codes(missing.verdict) == ["reference-not-attached"]
    assert not held.verdict.failed, held.verdict.fail_lines()
    assert held.reference.run.config == {"foresight": "myopic"}


def test_the_workflows_schema_decides_which_keys_exist(
    db: Session, tmp_path: Path
) -> None:
    """The default config stands in while the checkout has no schema file."""
    project, study = _study(db, tmp_path, None)

    def codes(key: str) -> list[str]:
        study.bundle = bundle_doc(key=key)
        db.commit()
        return fail_codes(gate(db, study, project).verdict)

    in_default_only = "scenario.clusters"
    assert "key-not-in-schema" in codes("renewable.onwind.bogus")
    assert "key-not-in-schema" not in codes(in_default_only)

    (Path(project.path) / "config" / "schema.default.json").write_text(
        json.dumps(SCHEMA)
    )
    assert "key-not-in-schema" in codes(in_default_only)
    assert codes(CHANGE_KEY) == []


@pytest.mark.parametrize(
    "schema",
    [
        schema_bomb(),
        {"properties": {"key": {"anyOf": [{"$ref": "#/properties/key"}]}}},
    ],
    ids=["fan-out", "self-reference"],
)
def test_write_bundle_refuses_a_schema_with_unbounded_alternatives(
    db: Session, tmp_path: Path, schema: dict[str, Any]
) -> None:
    project, study = _study(db, tmp_path, None)
    (Path(project.path) / "config" / "schema.default.json").write_text(
        json.dumps(schema)
    )
    user = db.scalar(select(User).where(User.username == "system"))
    session = db.get(AgentSession, study.session_id)
    bundle = Bundle.model_validate(bundle_doc(key="key"))

    verdict = edit.write_bundle(db, editor_access(project, user), session, bundle)

    assert "schema-too-complex" in fail_codes(verdict)


@pytest.mark.parametrize(
    "text",
    ['{"x": "' + "y" * (4 * 1024 * 1024) + '"}', "[" * 100_000],
    ids=["over-4-MiB", "too-deep"],
)
def test_an_unreadable_schema_is_a_finding(
    db: Session, tmp_path: Path, text: str
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    (Path(project.path) / "config" / "schema.default.json").write_text(text)

    verdict = gate(db, study, project).verdict

    assert "schema-unparseable" in fail_codes(verdict)
    assert str(tmp_path) not in verdict.fail_lines()


def test_a_bundle_may_change_a_key_that_a_workflow_edit_reads(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc(key="renewable.onwind.brand_new"))
    script = Path(project.path) / "scripts" / "build_renewable_profiles.py"

    before = fail_codes(gate(db, study, project).verdict)
    with script.open("a") as file:
        file.write("x = cfg['renewable']['onwind']['brand_new']\n")

    assert "key-not-in-schema" in before
    assert fail_codes(gate(db, study, project).verdict) == []


def test_an_impossible_date_in_the_default_config_is_a_finding(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    default = Path(project.path) / "config" / "config.default.yaml"
    default.write_text(default.read_text() + "day: 2013-02-30\n")

    verdict = gate(db, study, project).verdict

    assert "config-default-unparseable" in fail_codes(verdict)


@pytest.mark.parametrize("bomb", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("config.default.yaml", "config-default-unparseable"),
        ("config.yaml", "config-unparseable"),
    ],
    ids=["default", "installed"],
)
def test_a_bomb_in_a_project_config_fails_the_gate_once(
    db: Session, tmp_path: Path, name: str, code: str, bomb: str
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    (Path(project.path) / "config" / name).write_text(bomb)

    verdict = gate(db, study, project).verdict

    assert [c for c in fail_codes(verdict) if c.startswith("config-")] == [code]
    assert "is too large to load: " in verdict.fail_lines()


def test_a_broken_installed_config_fails_the_gate(db: Session, tmp_path: Path) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    (Path(project.path) / "config" / "config.yaml").write_text("secret: hunter2: x\n")

    verdict = gate(db, study, project).verdict

    assert "config-unparseable" in fail_codes(verdict)
    assert "hunter2" not in verdict.fail_lines()


@pytest.mark.parametrize(
    "text",
    [*YAML_BOMBS.values(), "secret: hunter2: x\n"],
    ids=[*YAML_BOMBS.keys(), "syntax"],
)
def test_a_broken_installed_config_fails_the_unprofiled_gate(
    db: Session, tmp_path: Path, text: str
) -> None:
    project, study = _study(
        db,
        tmp_path,
        bundle_doc(model="workflow"),
        workflow_url=FIXTURE_URL,
        specs=CORE_SPECS,
    )
    (Path(project.path) / "config" / "config.yaml").write_text(text)

    verdict = gate(db, study, project).verdict

    assert fail_codes(verdict) == ["config-unparseable"]
    assert "hunter2" not in verdict.fail_lines()


def test_an_unprofiled_bundle_too_deep_to_submit_fails_the_gate(
    db: Session, tmp_path: Path
) -> None:
    value: Any = 1
    for _ in range(55):
        value = [value]
    bundle = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    bundle["changes"][0]["value"] = value
    project, study = _study(
        db, tmp_path, bundle, workflow_url=FIXTURE_URL, specs=CORE_SPECS
    )

    assert fail_codes(gate(db, study, project).verdict) == ["config-unparseable"]


@pytest.mark.parametrize("profiled", [False, True], ids=["unprofiled", "profiled"])
def test_a_key_too_deep_to_dump_is_a_verdict(
    db: Session, tmp_path: Path, *, profiled: bool
) -> None:
    model = "alpha" if profiled else "workflow"
    bundle = bundle_doc(model=model, justified_by=SPECS_CITATION)
    bundle["changes"][0]["key"] = ".".join(["a"] * 400)
    project, study = _study(
        db,
        tmp_path,
        bundle,
        workflow_url=None if profiled else FIXTURE_URL,
        specs=None if profiled else CORE_SPECS,
    )

    codes = fail_codes(gate(db, study, project).verdict)

    assert "config-unparseable" in codes
    assert "key-too-long" in codes


def test_a_bundle_model_differing_from_the_bound_model_fails(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc(model="beta"))

    verdict = gate(db, study, project).verdict

    assert "model-mismatch" in fail_codes(verdict)
    assert "bundle model 'beta' but the project's model is 'alpha'" in (
        verdict.fail_lines()
    )


def test_the_second_submission_needs_a_trigger_naming_a_prior_run(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    prior = study_run(db, study=study).id

    missing = gate(db, study, project).verdict
    study.bundle = bundle_doc(
        trigger={"kind": "refinement", "prior_run_id": str(prior)}
    )
    db.commit()
    named = gate(db, study, project).verdict

    assert "trigger-missing" in fail_codes(missing)
    assert not named.failed, named.fail_lines()


def test_no_draft_is_bundle_missing(db: Session, tmp_path: Path) -> None:
    project, study = _study(db, tmp_path, None)

    gated = gate(db, study, project)

    assert gated.bundle is None
    assert fail_codes(gated.verdict) == ["bundle-missing"]


def test_a_draft_that_no_longer_validates_gives_schema_fails(
    db: Session, tmp_path: Path
) -> None:
    doc = bundle_doc()
    doc["changes"][0]["kind"] = "code"
    project, study = _study(db, tmp_path, doc)

    gated = gate(db, study, project)

    assert gated.bundle is None
    assert set(fail_codes(gated.verdict)) == {"schema"}


def test_failing_specs_fail_the_gate(db: Session, tmp_path: Path) -> None:
    specs = {k: v for k, v in GOOD_SPECS.items() if k != "foresight"}
    project, study = _study(db, tmp_path, bundle_doc(), specs=specs)

    verdict = gate(db, study, project).verdict

    assert "key-missing" in fail_codes(verdict)


def test_an_unsettled_specs_citation_fails_on_a_profiled_project(
    db: Session, tmp_path: Path
) -> None:
    cited = {"book": "specs", "card": "assumptions"}
    project, study = _study(db, tmp_path, bundle_doc(justified_by=cited))

    verdict = gate(db, study, project).verdict

    assert fail_codes(verdict) == ["specs-key-unsettled"]


def test_the_gate_writes_nothing(db: Session, tmp_path: Path) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    before = study.updated_at

    gate(db, study, project)
    db.refresh(study)

    assert study.updated_at == before
    assert db.scalars(select(StudyRun)).all() == []
