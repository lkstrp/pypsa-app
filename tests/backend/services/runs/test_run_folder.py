"""run_folder_of: the folder a run writes under results/, from its config snapshot."""

import logging
from pathlib import Path

import pytest

from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.services.runs.folder import run_folder_of


def _run(
    tmp_path: Path, snapshot: str | None, model_id: str | None = "pypsa-eur"
) -> Run:
    project = Project(name="p", path=str(tmp_path), model_id=model_id)
    return Run(project=project, config_snapshot=snapshot)


@pytest.mark.parametrize(
    ("snapshot", "expected"),
    [
        ("run:\n  name: test\n", "test"),
        ("run:\n  name: test\n  prefix: p\n", "p/test"),
        ("run:\n  name: ./a/../test/\n", "test"),
        ("run:\n  name: [a, b]\n", None),
        ("run:\n  name: {a: b}\n", None),
        ("run:\n  name: ''\n", None),
        ("run: [unclosed\n", None),
        ("- a\n- b\n", None),
        ("3\n", None),
        (None, None),
    ],
)
def test_run_folder_of_a_pypsa_eur_run(
    tmp_path: Path, snapshot: str | None, expected: str | None
) -> None:
    assert run_folder_of(_run(tmp_path, snapshot)) == expected


def test_a_generic_project_has_no_run_folder(tmp_path: Path) -> None:
    run = _run(tmp_path, "run:\n  name: test\n", model_id=None)

    assert run_folder_of(run) is None


def test_an_unparseable_project_config_has_no_run_folder_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("run: [unclosed\n")

    with caplog.at_level(logging.WARNING):
        assert run_folder_of(_run(tmp_path, "run:\n  name: test\n")) is None

    assert "project config does not parse" in caplog.text


def test_an_unparseable_snapshot_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert run_folder_of(_run(tmp_path, "run: [unclosed\n")) is None

    assert "config snapshot does not parse" in caplog.text
