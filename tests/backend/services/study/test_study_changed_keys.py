"""The key check of a study run, where what differs from the reference must be real."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from knowledge import ConfigLayout
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.services.study.checks.changed_keys import check_changed_keys
from pypsa_app.backend.services.study.checks.config_static import changed_keys
from pypsa_app.backend.services.study.checks.workflow_code import MAX_CODE_SIZE
from pypsa_app.backend.workflows.profile import WorkflowProfile
from tests.support.git import git
from tests.support.study import fail_codes, nested_aliases, registered_project
from tests.support.yaml_bombs import YAML_BOMBS, schema_bomb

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
    overdim={"type": "object", "additionalProperties": NUMBER},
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
    project: Project,
    study: dict[str, Any],
    reference: dict[str, Any] | None = None,
    workflow_base: str | None = None,
) -> Verdict:
    return check_changed_keys(
        project, PROFILE, reference or {}, study, workflow_base=workflow_base
    )


OVERDIM = {"decentral": 1.1, "central": 1.0}
# Subscripts the map by a variable and spells both of its default entries.
BY_VARIABLE = (
    'f = options["overdim"][system.kind]\nkind = "decentral" if local else "central"\n'
)


def _commit_map(project: Project, code: str, entries: dict[Any, Any]) -> None:
    """Commit a script reading the map `overdim` and its default entries."""
    assert project.path is not None
    checkout = Path(project.path)
    (checkout / "scripts" / "overdim.py").write_text(code)
    _edit(project, "config/config.default.yaml", yaml.safe_dump({"overdim": entries}))
    git("add", ".", cwd=checkout)
    git("commit", "-q", "-m", "map", cwd=checkout)


def _edit(project: Project, name: str, text: str) -> None:
    assert project.path is not None
    with (Path(project.path) / name).open("a") as file:
        file.write(text)


def _break_the_listing(checkout: Path) -> None:
    """Keep the baseline commit resolvable, but make its files unlistable."""
    tree = git("rev-parse", "HEAD^{tree}", cwd=checkout)
    (checkout / ".git" / "objects" / tree[:2] / tree[2:]).unlink()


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
        ({"ptes": {"max_tmp": 80}}, "dead-key", "ptes.max_tmp"),
        ({"cop": {"heat_los": 0.2}}, "dead-key", "cop.heat_los"),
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
    ("study", "key", "hint"),
    [
        ({"solar": {"block.sizee": 2}}, "block.sizee", "did you mean 'block.size'?"),
        ({"solar": {"block": {"si.ze": 2}}}, "si.ze", None),
    ],
    ids=["typo", "two-levels-deep"],
)
def test_a_mistyped_dotted_key_is_refused_by_its_own_name(
    project: Project, study: dict[str, Any], key: str, hint: str | None
) -> None:
    verdict = _check(project, study)

    msg = next(f.msg for f in verdict.findings if f.code == "dotted-key")
    assert f"'{key}'" in msg
    assert hint is None or hint in msg


@pytest.mark.parametrize(("depth", "hinted"), [(3, True), (12, False)])
def test_the_nested_hint_bounds_its_search_in_a_recursive_schema(
    project: Project, depth: int, *, hinted: bool
) -> None:
    node = {"$ref": "#/definitions/node"}
    assert project.path is not None
    checkout = Path(project.path)
    (checkout / "config" / "schema.json").write_text(
        json.dumps(
            {
                **_object(deep=node),
                "definitions": {"node": _object(a=node, b=node)},
            }
        )
    )
    git("commit", "-qam", "schema", cwd=checkout)

    # One letter off a declared path, so only the cap on paths withholds the hint.
    verdict = _check(project, {"deep": {"a." * (depth - 1) + "ax": 1}})

    msg = next(f.msg for f in verdict.findings if f.code == "dotted-key")
    assert ("did you mean" in msg) is hinted


def test_a_nested_key_written_with_a_dot_is_not_suggested_back(
    project: Project,
) -> None:
    verdict = _check(project, {"solar": {"block.size": 2}})

    msg = next(f.msg for f in verdict.findings if f.code == "dotted-key")
    assert "did you mean" not in msg


@pytest.mark.parametrize("key", ["max.temp", "max_temp.x"])
def test_a_dotted_typo_in_a_map_of_options_is_refused(
    project: Project, key: str
) -> None:
    verdict = _check(project, {"ptes": {key: 80}})

    assert "dotted-key" in fail_codes(verdict)


def test_a_dotted_typo_in_a_fixed_map_is_refused(project: Project) -> None:
    _commit_map(project, BY_VARIABLE, OVERDIM)

    verdict = _check(project, {"overdim": {"dec.entral": 1.5}})

    assert "dotted-key" in fail_codes(verdict)


def _commit_schema(project: Project, **properties: Any) -> None:
    assert project.path is not None
    checkout = Path(project.path)
    schema = {**SCHEMA, "properties": {**SCHEMA["properties"], **properties}}
    (checkout / "config" / "schema.json").write_text(json.dumps(schema))
    git("commit", "-qam", "schema", cwd=checkout)


@pytest.mark.parametrize(
    "schema",
    [
        schema_bomb(),
        {"properties": {"key": {"anyOf": [{"$ref": "#/properties/key"}]}}},
    ],
    ids=["fan-out", "self-reference"],
)
def test_a_schema_with_unbounded_alternatives_is_refused(
    project: Project, schema: dict[str, Any]
) -> None:
    assert project.path is not None
    (Path(project.path) / "config" / "schema.json").write_text(json.dumps(schema))

    assert "schema-too-complex" in fail_codes(_check(project, {"key": "x"}))


def test_a_dotted_entry_of_a_fixed_map_read_as_a_literal_passes(
    project: Project,
) -> None:
    _commit_map(project, BY_VARIABLE + 'options["overdim"]["mix.ed"]\n', OVERDIM)

    assert _check(project, {"overdim": {"mix.ed": 1.5}}).failed is False


def test_a_dotted_key_below_a_known_entry_of_a_fixed_map_passes(
    project: Project,
) -> None:
    entry = {"anyOf": [NUMBER, {"type": "object", "additionalProperties": True}]}
    _commit_schema(project, overdim={"type": "object", "additionalProperties": entry})
    _commit_map(project, BY_VARIABLE, OVERDIM)

    assert _check(project, {"overdim": {"central": {"a.b": 1}}}).failed is False


@pytest.mark.parametrize(
    ("edit", "failed"),
    [("c['solar']['brand.new']\n", False), ("x = 1\n", True)],
    ids=["newly-spelled", "spelled-before"],
)
def test_a_dotted_key_passes_when_an_edit_newly_spells_it(
    project: Project, edit: str, *, failed: bool
) -> None:
    assert project.path is not None
    if failed:
        _edit(project, "scripts/old.py", "c['solar']['brand.new']\n")
        git("commit", "-qam", "read", cwd=Path(project.path))
    _edit(project, "scripts/old.py", edit)

    verdict = _check(project, {"solar": {"brand.new": 2}})

    assert ("dotted-key" in fail_codes(verdict)) is failed


def test_a_dotted_key_passes_without_a_schema_or_defaults(project: Project) -> None:
    assert project.path is not None
    for name in ("config/config.default.yaml", "config/schema.json"):
        (Path(project.path) / name).unlink()

    verdict = check_changed_keys(project, None, {}, {"solar": {"a.b": 2}})

    assert "dotted-key" not in fail_codes(verdict)


def test_an_unlisted_edit_does_not_fail_a_key_with_nothing_to_compare_against(
    project: Project,
) -> None:
    assert project.path is not None
    checkout = Path(project.path)
    (checkout / "config" / "schema.json").unlink()
    (checkout / "config" / "config.default.yaml").unlink()
    git("commit", "-qam", "drop", cwd=checkout)
    _break_the_listing(checkout)
    check = check_changed_keys(project, None, {}, {"solar": {"a.b": 2}})

    assert "workflow-edits-unknown" not in fail_codes(check)
    assert "dotted-key" not in fail_codes(check)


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


def _commit_an_edit(project: Project) -> str:
    """Commit a script newly reading `solar.brand_new`, return the `HEAD` before it."""
    assert project.path is not None
    checkout = Path(project.path)
    before = git("rev-parse", "HEAD", cwd=checkout)
    _edit(project, "scripts/solve.py", "c['solar']['brand_new']\n")
    git("commit", "-q", "-am", "edit", cwd=checkout)
    return before


def test_a_committed_edit_still_admits_its_key_from_the_base(
    project: Project,
) -> None:
    base = _commit_an_edit(project)

    admitted = _check(project, {"solar": {"brand_new": 2}}, workflow_base=base)
    unread = _check(project, {"solar": {"nobody": 2}}, workflow_base=base)

    assert admitted.failed is False
    assert "key-not-in-schema" in fail_codes(unread)


def test_a_base_that_no_longer_resolves_falls_back_to_head(project: Project) -> None:
    _commit_an_edit(project)
    _edit(project, "scripts/solve.py", "c['solar']['uncommitted']\n")
    gone = "0" * 40

    pending = _check(project, {"solar": {"uncommitted": 2}}, workflow_base=gone)
    committed = _check(project, {"solar": {"brand_new": 2}}, workflow_base=gone)

    assert pending.failed is False
    assert "key-not-in-schema" in fail_codes(committed)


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


@pytest.mark.parametrize(
    "elsewhere", ["", "x = 'decentralised'\n"], ids=["unread", "spelled-elsewhere"]
)
def test_an_unlisted_name_in_a_fixed_map_is_refused_with_the_known_ones(
    project: Project, elsewhere: str
) -> None:
    _commit_map(project, BY_VARIABLE + elsewhere, OVERDIM)

    verdict = _check(project, {"overdim": {"decentralised": 1.5}})

    assert fail_codes(verdict) == ["unlisted-name"]
    msg = next(f.msg for f in verdict.findings if f.level == "fail")
    assert "'overdim.decentralised'" in msg
    assert "decentral, central" in msg


@pytest.mark.parametrize(
    ("code", "entries", "key"),
    [
        (BY_VARIABLE + "for kind in options['overdim']: pass\n", OVERDIM, "mixed"),
        (BY_VARIABLE + 'options["overdim"].items()\n', OVERDIM, "mixed"),
        (BY_VARIABLE + 'f = options["overdim"]\n', OVERDIM, "mixed"),
        (BY_VARIABLE, {}, "mixed"),
        ('f = options["overdim"][system.kind]\n', OVERDIM, "mixed"),
        (BY_VARIABLE + "x = '2020', '2030'\n", {"2020": 1.0, "2030": 1.0}, 2040),
        (BY_VARIABLE + 'options["overdim"]["mixed"]\n', OVERDIM, "mixed"),
        (
            'f = options["overdim"]\na = f["central"]\nb = f["mixed"]\n',
            OVERDIM,
            "mixed",
        ),
    ],
    ids=[
        "loop",
        "items",
        "alias",
        "empty-defaults",
        "entries-not-spelled",
        "new-year",
        "read-as-literal",
        "read-below-an-assigned-name",
    ],
)
def test_a_new_name_in_a_map_that_is_not_fixed_passes(
    project: Project, code: str, entries: dict[str, float], key: str | int
) -> None:
    _commit_map(project, code, entries)

    assert _check(project, {"overdim": {key: 1.5}}).failed is False


def test_the_index_of_a_table_is_no_read_of_a_map(project: Project) -> None:
    code = "x = costs.at['overdim', 'central']; c['overdim']; y['mixed']\n"
    _commit_map(project, code, {"central": 1.0})

    assert _check(project, {"overdim": {"mixed": 1.5}}).failed is False


BY_NAME = 'f = options["overdim"]\na = f["central"]; b = f["decentral"]\n'


@pytest.mark.parametrize(
    ("edit", "failures"),
    [("", ["dead-key"]), ("c = f['mixed']\n", [])],
    ids=["spelled-elsewhere", "read-by-an-edit"],
)
def test_a_new_name_in_a_map_read_by_name_needs_a_read_of_that_map(
    project: Project, edit: str, failures: list[str]
) -> None:
    _commit_map(project, BY_NAME + 'x["mixed"]\n', OVERDIM)
    _edit(project, "scripts/overdim.py", edit)

    verdict = _check(project, {"overdim": {"mixed": 1.5}})

    assert fail_codes(verdict) == failures


def test_a_new_name_passes_in_a_looped_map_whose_entries_are_spelled_elsewhere(
    project: Project,
) -> None:
    code = "f(\n    kinds=c['overdim'],\n)\nfor k in kinds.items(): pass\n"
    _commit_map(project, code + "x['decentral']; x['central']\n", OVERDIM)

    assert _check(project, {"overdim": {"mixed": 1.5}}).failed is False


LOOPED = "for k, v in c['overdim'].items(): pass\nx = c['overdim']['central']\n"


@pytest.mark.parametrize(
    ("code", "key", "failures"),
    [
        (LOOPED, "decentral", []),
        (LOOPED, "mixed", []),
        (LOOPED + "y = c['overdim']['decentral']\n", "mixed", ["dead-key"]),
    ],
    ids=["listed", "new", "new-beside-entries-all-spelled"],
)
def test_a_looped_map_is_open_unless_code_spells_each_entry(
    project: Project, code: str, key: str, failures: list[str]
) -> None:
    _commit_map(project, code, OVERDIM)

    assert fail_codes(_check(project, {"overdim": {key: 1.5}})) == failures


def test_a_name_that_an_uncommitted_edit_spells_passes(project: Project) -> None:
    _commit_map(project, BY_VARIABLE, OVERDIM)
    _edit(project, "scripts/overdim.py", "extra = 'mixed'\n")

    assert _check(project, {"overdim": {"mixed": 1.5}}).failed is False


FIELDS = {"decentral": {"factor": 1.0}, "central": {"factor": 1.0}}


def _commit_fields(project: Project, entry: dict[str, Any]) -> None:
    """Commit `overdim` as a map whose entries each hold a `factor`."""
    _commit_schema(project, overdim={"type": "object", "additionalProperties": entry})
    _commit_map(project, BY_VARIABLE + 'options["overdim"][k]["factor"]\n', FIELDS)


def test_an_unlisted_name_is_refused_when_the_schema_names_the_entry_fields(
    project: Project,
) -> None:
    _commit_fields(project, _object(factor=NUMBER))

    verdict = _check(project, {"overdim": {"decentralised": {"factor": 2.0}}})

    assert fail_codes(verdict) == ["unlisted-name"]


def test_an_edit_newly_spelling_an_unlisted_entry_admits_its_field(
    project: Project,
) -> None:
    _commit_fields(project, {"type": "object", "additionalProperties": True})
    _edit(project, "scripts/overdim.py", "extra = 'mixed'\n")

    assert _check(project, {"overdim": {"mixed": {"factor": 2.0}}}).failed is False


@pytest.mark.parametrize(
    ("edit", "failures"),
    [("extra = 'mixed'\n", []), ("x = 1\n", ["unlisted-name"])],
    ids=["newly-spelled", "not-spelled"],
)
def test_a_dotted_key_below_an_unlisted_entry_is_judged_with_that_entry(
    project: Project, edit: str, failures: list[str]
) -> None:
    entry = {"type": "object", "additionalProperties": True}
    _commit_schema(project, overdim={"type": "object", "additionalProperties": entry})
    _commit_map(project, BY_VARIABLE, OVERDIM)
    _edit(project, "scripts/overdim.py", edit)

    verdict = _check(project, {"overdim": {"mixed": {"a.b": 2.0}}})

    assert fail_codes(verdict) == failures


@pytest.mark.parametrize(
    ("study", "hint"),
    [
        ({"solar": {"capp": 2}}, "did you mean 'solar.cap'?"),
        ({"ptes": {"max_tmp": 80}}, "known names: max_temp, depth"),
    ],
    ids=["sibling", "options"],
)
def test_a_refusal_names_the_closest_valid_keys(
    project: Project, study: dict[str, Any], hint: str
) -> None:
    verdict = _check(project, study)

    assert any(hint in f.msg for f in verdict.findings if f.level == "fail")


def test_a_refused_default_is_not_listed_as_a_known_name(project: Project) -> None:
    verdict = _check(project, {"ptes": {"depth": 2}})

    msg = next(f.msg for f in verdict.findings if f.code == "dead-key")
    assert msg.endswith("known names: max_temp")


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
    _break_the_listing(checkout)

    verdict = _check(project, {"solar": {"capp": 2}})

    assert fail_codes(verdict) == [
        "workflow-edits-unknown",
        "key-not-in-schema",
        "dead-key",
    ]


def test_each_workflow_file_is_read_once_for_many_keys(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: Counter[str] = Counter()
    open_file = Path.open

    def counting(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.suffix in (".py", ".smk"):
            reads[path.name] += 1
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting)

    verdict = _check(project, {"solar": {f"nobody{i}": i for i in range(300)}})

    assert fail_codes(verdict).count("dead-key") == 300
    assert reads == {"solve.py": 1, "old.py": 1, "heat.smk": 1, "heat.py": 1}


def test_each_baseline_file_is_loaded_once_for_many_keys(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(project, "scripts/solve.py", "c['other']\n")
    _edit(project, "scripts/old.py", "c['other']\n")
    loads: Counter[str] = Counter()
    run = subprocess.run

    def counting(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        if "show" in argv:
            loads[argv[-1].partition(":")[2]] += 1
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting)

    verdict = _check(project, {"solar": {f"nobody{i}": i for i in range(300)}})

    assert "key-not-in-schema" in fail_codes(verdict)
    assert loads == {"scripts/solve.py": 1, "scripts/old.py": 1}


def test_more_changed_keys_than_the_cap_are_refused_with_both_numbers(
    project: Project,
) -> None:
    verdict = _check(project, {"solar": {f"nobody{i}": i for i in range(2001)}})

    assert [f.code for f in verdict.findings] == ["too-many-changes"]
    assert "2001" in verdict.findings[0].msg
    assert "2000" in verdict.findings[0].msg


def test_more_dotted_keys_than_the_cap_are_refused(project: Project) -> None:
    def chain(depth: int) -> Any:
        return {"y.y": chain(depth - 1)} if depth else 1

    verdict = _check(project, {"fill": {f"x.{i}": chain(20) for i in range(100)}})

    assert fail_codes(verdict) == ["too-many-changes"]


def test_a_changed_key_longer_than_the_cap_is_refused(project: Project) -> None:
    verdict = _check(project, {"fill": {"a." * 250: 1}})

    assert fail_codes(verdict) == ["key-too-long"]


def test_more_workflow_code_than_the_cap_is_refused(project: Project) -> None:
    _edit(project, "scripts/large.py", "#" * (MAX_CODE_SIZE + 1))

    verdict = _check(project, {"solar": {"cap": 2}})

    assert fail_codes(verdict) == ["workflow-too-large"]


def test_as_many_changed_keys_as_the_cap_are_checked(project: Project) -> None:
    verdict = _check(project, {"co2": {str(i): 1.0 for i in range(2000)}})

    assert verdict.failed is False
    assert sum(f.code == "live-consumer" for f in verdict.findings) == 2000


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


def test_a_too_large_checkout_config_names_the_limit_it_broke(
    project: Project,
) -> None:
    _edit(project, "config/config.yaml", YAML_BOMBS["depth"])

    verdict = _check(project, {"solar": {"cap": 2}})

    assert "nest" in verdict.fail_lines()
    assert "alias" not in verdict.fail_lines()


@pytest.mark.parametrize("bomb", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
@pytest.mark.parametrize(
    ("name", "codes"),
    [
        ("config.default.yaml", ["config-default-unparseable", "config-too-large"]),
        ("config.yaml", ["config-too-large"]),
    ],
    ids=["default", "installed"],
)
def test_a_bomb_in_a_checkout_config_is_refused(
    project: Project, name: str, codes: list[str], bomb: str
) -> None:
    _edit(project, f"config/{name}", bomb)

    verdict = _check(project, {"solar": {"cap": 2}})

    assert fail_codes(verdict) == codes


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


@pytest.mark.parametrize(
    "code",
    [
        "x = factor(f)\n",
        "x = factor(f).sum()\n",
        "x = factor(options['overdim'])\n",
        "g = f\n",
    ],
    ids=["alias", "alias-with-result-read", "map", "second-alias"],
)
def test_a_new_name_passes_in_a_map_read_by_name_and_passed_on(
    project: Project, code: str
) -> None:
    helper = "def factor(opts):\n    return opts['mixed']\n"
    _commit_map(project, BY_NAME + helper + code, OVERDIM)

    assert _check(project, {"overdim": {"mixed": 1.5}}).failed is False
