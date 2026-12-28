"""The key check of a study run, where what differs from the reference must be real."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from knowledge import ConfigLayout
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.services.study.checks.changed_keys import (
    changed_keys,
    check_changed_keys,
)
from pypsa_app.backend.workflows.profile import WorkflowProfile
from tests.support.git import git
from tests.support.study import fail_codes, nested_aliases, registered_project

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.study import Verdict

LAYOUT = ConfigLayout(
    defaults=("config/config.default.yaml",),
    installed=("config/config.yaml",),
    schema_file="config/schema.json",
)
PROFILE = WorkflowProfile.model_construct(config=LAYOUT)


def _object(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties}


NUMBER = {"type": "number"}
SCHEMA = _object(
    solar=_object(
        cap=NUMBER, on={"type": "boolean"}, unread=NUMBER, block=_object(size=NUMBER)
    ),
    fill={"type": "object", "additionalProperties": True},
    ptes={"type": "object", "additionalProperties": True},
    cop={"type": "object", "additionalProperties": True},
    extra=_object(limit=NUMBER),
    co2={"type": "object", "additionalProperties": NUMBER},
    sectors=_object(**{"heat500+": NUMBER}),
)
FILES = {
    "config/config.default.yaml": yaml.safe_dump(
        {
            "solar": {"cap": 1.0, "on": True, "opts": {"n": 1}},
            "fill": {"feas.tol": 1},
            "ptes": {"max_temp": 90, "depth": 1},
            "cop": {"heat_loss": 0.1, "min_lift": 5},
        }
    ),
    "config/schema.json": json.dumps(SCHEMA),
    "scripts/solve.py": (
        "cap = c['solar']['cap']\nc['co2']; c['heat500+']; c['solar']; c['fill']\n"
    ),
    "scripts/old.py": "c['limit']; c['old_name']\n",
    "rules/heat.smk": "get('ptes', 'max_temp'); get('cop')\n",
    "scripts/heat.py": "p['heat_loss']; p[\n    'min_lift'\n]\n",
}


@pytest.fixture
def project(engine_db: Session, tmp_path: Path) -> Project:
    checkout = tmp_path / "checkout"
    for name, text in FILES.items():
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text(text)
    git("init", "-q", "-b", "main", cwd=checkout)
    git("add", ".", cwd=checkout)
    git("commit", "-q", "-m", "init", cwd=checkout)
    user = User(username="keys", role=UserRole.MEMBER)
    engine_db.add(user)
    engine_db.commit()
    return registered_project(engine_db, user, checkout)


def _check(
    project: Project, study: dict[str, Any], reference: dict[str, Any] | None = None
) -> Verdict:
    return check_changed_keys(project, PROFILE, reference or {}, study)


def _edit(project: Project, name: str, text: str) -> None:
    assert project.path is not None
    with (Path(project.path) / name).open("a") as file:
        file.write(text)


@pytest.mark.parametrize(
    ("study", "code", "key"),
    [
        ({"solar": {"capp": 2}}, "key-not-in-schema", "solar.capp"),
        ({"solar": {"unread": 2}}, "dead-key", "unread"),
        ({"solar": {"cap": "lots"}}, "type-mismatch", "solar.cap"),
        ({"solar": {"on": 1}}, "type-mismatch", "solar.on"),
        ({"extra": {"limitt": 2}}, "key-not-in-schema", "extra.limitt"),
        ({"solar.cap": 2}, "dotted-key", "solar.cap"),
        ({"solar": {"opts.n": 2}}, "dotted-key", "opts.n"),
        ({"solar": {"block.size": 2}}, "dotted-key", "block.size"),
        ({"ptes": {"max_tmp": 80}}, "dead-key", "max_tmp"),
        ({"cop": {"heat_los": 0.2}}, "dead-key", "heat_los"),
    ],
    ids=[
        "mistyped",
        "unread",
        "wrong-type",
        "number-for-bool",
        "new-block-typo",
        "dotted-top-level",
        "dotted-in-defaults",
        "dotted-in-schema",
        "typo-in-open-options",
        "typo-in-options-under-another-name",
    ],
)
def test_a_bad_changed_key_is_refused_by_name(
    project: Project, study: dict[str, Any], code: str, key: str
) -> None:
    verdict = _check(project, study)

    assert code in fail_codes(verdict)
    assert f"'{key}'" in next(f.msg for f in verdict.findings if f.code == code)


@pytest.mark.parametrize(
    "study",
    [
        {"solar": {"cap": 2}},
        {"co2": {2030: 0.5}},
        {"sectors": {"heat500+": 2}},
        {"fill": {"feas.tol": 2}},
        {"fill": {"new.tol": 2}},
        {"fill": {"row name": 2}},
        {"co2": {"row name": 2}},
    ],
    ids=[
        "known",
        "year",
        "symbol-ending",
        "real-dotted",
        "open-block",
        "open-map-entry",
        "typed-map-entry",
    ],
)
def test_a_declared_and_read_key_passes(
    project: Project, study: dict[str, Any]
) -> None:
    assert _check(project, study).failed is False


def test_a_value_the_checkout_config_already_holds_is_no_change(
    project: Project,
) -> None:
    _edit(project, "config/config.yaml", "stray: 1\n")

    assert _check(project, {"solar": {"cap": 1.0}}).findings == []


def test_a_key_only_an_edited_file_reads_passes(project: Project) -> None:
    _edit(project, "scripts/solve.py", "c['solar']['brand_new']\n")

    assert _check(project, {"solar": {"brand_new": 2}}).failed is False


@pytest.mark.parametrize(
    ("study", "failed"),
    [
        ({"north_link": {"cap": 2}}, False),
        ({"north_link": {"capp": 2}}, True),
        ({"fill2": {"cap": 2}}, True),
        ({"extra": {"cap": 2}}, True),
        ({"solar": {"limit": 2}}, False),
    ],
    ids=["new-block", "mistyped-leaf", "unread-block", "other-block", "known-block"],
)
def test_an_edit_admits_the_key_it_reads_by_a_name_used_before(
    project: Project, study: dict[str, Any], *, failed: bool
) -> None:
    _edit(project, "scripts/solve.py", "c['north_link']['cap']\n")
    _edit(project, "scripts/old.py", "c['solar']['limit']\n")

    assert _check(project, study).failed is failed


@pytest.mark.parametrize(
    ("code", "failed"),
    [
        ("for line, cap in c['line_caps'].items(): pass\n", False),
        ("caps = c.get('line_caps', {})\nfor line in caps: pass\n", False),
        ("cap = c['line_caps'][line]\n", False),
        ("cap = c['line_caps']['DE0 2']\n", True),
        ("for i in range(c['line_caps']['DE0 2']): pass\n", True),
        ("caps = c['line_caps']\ncap = caps['DE0 2']\n", True),
        ("x = [k for k in\n     c['line_caps']]\n", False),
        ("x = '" + "for a in b " * 5000 + "'\n", True),
        ("x = f(" + "line_caps," * 20000 + "\n", True),
        ("a = c['line_caps']\n" * 5000, True),
    ],
    ids=[
        "items",
        "alias",
        "lookup",
        "other-entry",
        "range",
        "alias-other-entry",
        "loop-over-two-lines",
        "many-loop-words",
        "many-names-in-a-call",
        "many-aliases",
    ],
)
def test_an_edit_admits_the_entries_of_a_new_block_it_looks_up_as_data(
    project: Project, code: str, *, failed: bool
) -> None:
    _edit(project, "scripts/solve.py", code)

    assert _check(project, {"line_caps": {"DE0 1": 2000}}).failed is failed


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "read-before"])
def test_a_name_read_at_the_baseline_does_not_admit_a_key(
    project: Project, *, edited: bool
) -> None:
    if edited:
        _edit(project, "scripts/old.py", "x = 1\n")

    verdict = _check(project, {"solar": {"old_name": 2}})

    assert "key-not-in-schema" in fail_codes(verdict)


def test_unlisted_workflow_edits_refuse_the_key_and_say_so(project: Project) -> None:
    assert project.path is not None
    checkout = Path(project.path)
    # The baseline commit still resolves, but its files can no longer be listed.
    tree = git("rev-parse", "HEAD^{tree}", cwd=checkout)
    (checkout / ".git" / "objects" / tree[:2] / tree[2:]).unlink()

    verdict = _check(project, {"solar": {"capp": 2}})

    assert fail_codes(verdict) == [
        "workflow-edits-unknown",
        "key-not-in-schema",
        "dead-key",
    ]


def test_an_unparseable_checkout_config_is_refused_without_its_text(
    project: Project,
) -> None:
    _edit(project, "config/config.yaml", "secret: hunter2: x\n")

    verdict = _check(project, {"solar": {"cap": 2}})

    assert fail_codes(verdict) == ["config-unparseable"]
    assert "hunter2" not in verdict.fail_lines()


@pytest.mark.parametrize(
    "text",
    ["secret: hunter2: x\n", "hunter2: 2013-02-30\n"],
    ids=["syntax", "impossible-date"],
)
def test_an_unparseable_default_config_is_refused_without_its_text(
    project: Project, text: str
) -> None:
    _edit(project, "config/config.default.yaml", text)

    verdict = _check(project, {"solar": {"cap": 2}})

    assert "config-default-unparseable" in fail_codes(verdict)
    assert "hunter2" not in verdict.fail_lines()


def test_nested_aliases_in_the_checkout_config_are_refused(project: Project) -> None:
    _edit(project, "config/config.yaml", nested_aliases(60))

    verdict = _check(project, {"solar": {"cap": 2}})

    assert fail_codes(verdict) == ["config-too-large"]


def test_changed_keys_descends_into_new_blocks_and_keeps_year_keys() -> None:
    reference = {"a": {"b": 1, "c": 2}}
    study = {
        "a": {"b": 1, "c": 3},
        "new": {"inner": {"leaf": True}},
        "co2": {2030: 0.5},
    }

    assert changed_keys(reference, study) == [
        ("a.c", 3),
        ("new.inner.leaf", True),
        ("co2.2030", 0.5),
    ]


def test_changed_keys_stops_at_the_parent_of_a_dotted_key() -> None:
    study = {"costs": {"fill": {"a.b": 1, "c.d": 2}}}

    assert changed_keys({}, study) == [("costs.fill", {"a.b": 1, "c.d": 2})]


def test_changed_keys_keeps_an_empty_block_that_is_new_or_replaces_a_value() -> None:
    reference = {"s": {"cap": 1.0}, "kept": {"block": {"a": 1}}}
    study = {"s": {"cap": {}}, "kept": {"block": {}}, "typo": {}}

    assert changed_keys(reference, study) == [("s.cap", {}), ("typo", {})]
