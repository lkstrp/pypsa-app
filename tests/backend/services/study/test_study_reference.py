"""The reference check: the registered run a bundle starts from."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import yaml

from knowledge import KnowledgeError, Registry
from pypsa_app.backend.services.study.checks.reference import (
    check_reference,
    first_file,
    reference_config,
)
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge
from tests.support.study import fail_codes

if TYPE_CHECKING:
    from pathlib import Path

    from knowledge.runs import RunEntry
    from pypsa_app.backend.schemas.study import Verdict

SOLVED = "results/alpha-base/networks/solved_2030.nc"
# The fixture run's own pin.
PIN = "ee7c6d86e475ee17a6af6d49ebf5ba8118b16723"


def _check(
    reference: str | None,
    *,
    attached: bool = True,
    sha: str | None = PIN,
    run_dir: str | None = "mine/",
    known: bool = True,
) -> Verdict:
    return check_reference(
        reference,
        runs=fixture_knowledge() if known else None,
        workflow_sha=sha,
        in_project=lambda path: attached and path == SOLVED,
        run_dir=run_dir,
    )


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_a_solved_reference_whose_files_are_in_the_project_passes() -> None:
    verdict = _check("alpha-base")

    assert not verdict.failed, verdict.fail_lines()
    assert _codes(verdict, "pass") == ["reference-resolved"]
    assert _codes(verdict, "warn") == []


def test_a_bundle_without_a_reference_has_nothing_to_resolve() -> None:
    assert _check(None).findings == []


def test_an_unknown_reference_fails() -> None:
    assert fail_codes(_check("nope")) == ["reference-unknown"]


def test_a_reference_needs_a_knowledge_base() -> None:
    assert fail_codes(_check("alpha-base", known=False)) == ["reference-unknown"]
    assert _check(None, known=False).findings == []


def test_a_reference_that_is_not_solved_fails() -> None:
    assert fail_codes(_check("alpha-variant")) == ["reference-not-solved"]


def test_a_reference_whose_files_are_not_in_the_project_fails() -> None:
    verdict = _check("alpha-base", attached=False)

    assert fail_codes(verdict) == ["reference-not-attached"]
    assert "is not in the project" in verdict.fail_lines()


def test_a_reference_solved_at_another_commit_warns() -> None:
    verdict = _check("alpha-base", sha="0" * 40)

    assert not verdict.failed
    assert _codes(verdict, "warn") == ["reference-pin-mismatch"]


def test_a_run_may_not_write_to_a_registered_runs_folder() -> None:
    assert fail_codes(_check("alpha-base", run_dir="alpha-base/")) == ["run-name-taken"]
    # The folder is taken whether or not the bundle names a reference.
    assert fail_codes(_check(None, run_dir="alpha-variant/")) == ["run-name-taken"]
    assert not _check(None, run_dir="").failed


def test_an_unreadable_run_registry_fails_the_folder_check() -> None:
    class Broken:
        def runs(self) -> list[RunEntry]:
            raise KnowledgeError("malformed")

    verdict = check_reference(
        None, runs=Broken(), workflow_sha=None, in_project=bool, run_dir="mine/"
    )
    assert fail_codes(verdict) == ["run-registry-unreadable"]


def test_the_reference_config_is_the_runs_config_mapping() -> None:
    kb = fixture_knowledge()

    assert reference_config("alpha-base", kb) == {"foresight": "myopic"}
    assert reference_config(None, kb) is None
    assert reference_config("nope", kb) is None
    assert reference_config("alpha-base", None) is None


def test_the_reference_config_carries_the_runs_own_changes(tmp_path: Path) -> None:
    tree = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, tree)
    card = tree / "models" / "alpha" / "runs" / "alpha-base.yaml"
    change = {"key": "run.name", "value": "alpha-base", "why": "own folder"}
    doc = yaml.safe_load(card.read_text()) | {"changes": [change]}
    card.write_text(yaml.safe_dump(doc))
    kb = Registry.open(tree).knowledge("alpha")

    assert reference_config("alpha-base", kb) == {
        "foresight": "myopic",
        "run": {"name": "alpha-base"},
    }


def test_the_first_file_is_the_earliest_horizons() -> None:
    assert first_file(fixture_knowledge().run("alpha-base")) == SOLVED
    assert first_file(fixture_knowledge().run("alpha-variant")) is None
