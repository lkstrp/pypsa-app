"""run_folder_of: the folder a run writes under results/, from its config snapshot."""

import logging
from pathlib import Path

import pytest

from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.services.runs.folder import run_folder_for, run_folder_of
from tests.support.study import nested_aliases
from tests.support.yaml_bombs import YAML_BOMBS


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
        ("run:\n  name: all\n  scenarios: {enable: true}\n", None),
        ("run:\n  name: all\n  scenarios: {enable: false}\n", "all"),
        ("run:\n  name: test\n  scenarios: {enable: true}\n", "test"),
        ("run: [unclosed\n", None),
        ("run:\n  name: test\nsnapshots: {start: 2013-02-30}\n", None),
        ("- a\n- b\n", None),
        ("3\n", None),
        (None, None),
    ],
)
def test_run_folder_of_a_pypsa_eur_run(
    tmp_path: Path, snapshot: str | None, expected: str | None
) -> None:
    assert run_folder_of(_run(tmp_path, snapshot)) == expected


def test_a_run_folder_is_derived_before_there_is_a_run(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path), model_id="pypsa-eur")

    assert run_folder_for(project, "run:\n  name: test\n") == "test"
    assert run_folder_for(project, None) is None


def test_a_generic_project_has_no_run_folder(tmp_path: Path) -> None:
    run = _run(tmp_path, "run:\n  name: test\n", model_id=None)

    assert run_folder_of(run) is None


@pytest.mark.parametrize(
    "config",
    [b"run: [unclosed\n", b"start: 2013-02-30\n", b"name: \xff\n"],
    ids=["syntax", "impossible-date", "not-utf-8"],
)
def test_an_unparseable_project_config_has_no_run_folder_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, config: bytes
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_bytes(config)

    with caplog.at_level(logging.WARNING):
        assert run_folder_of(_run(tmp_path, "run:\n  name: test\n")) is None

    assert "project config does not parse" in caplog.text


@pytest.mark.parametrize(
    "snapshot",
    ["run: [unclosed\n", "start: 2013-02-30\n"],
    ids=["syntax", "impossible-date"],
)
def test_an_unparseable_snapshot_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, snapshot: str
) -> None:
    with caplog.at_level(logging.WARNING):
        assert run_folder_of(_run(tmp_path, snapshot)) is None

    assert "config snapshot does not parse" in caplog.text


def _project_config(tmp_path: Path, name: str, text: str) -> None:
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / name).write_text(text)


def test_the_folder_is_read_across_the_config_layers(tmp_path: Path) -> None:
    _project_config(tmp_path, "config.default.yaml", "run: {prefix: p, name: a}\n")
    _project_config(tmp_path, "config.yaml", "run: {name: b}\n")

    assert run_folder_of(_run(tmp_path, "{}\n")) == "p/b"
    assert run_folder_of(_run(tmp_path, "run:\n  name: c\n")) == "p/c"
    assert run_folder_of(_run(tmp_path, "run: off\n")) is None


def test_nested_aliases_in_the_project_configs_are_refused(tmp_path: Path) -> None:
    # Merging the two files would take 2**60 steps.
    for name in ("config.default.yaml", "config.yaml"):
        _project_config(tmp_path, name, nested_aliases(60))

    assert run_folder_of(_run(tmp_path, "run:\n  name: test\n")) is None


@pytest.mark.parametrize("where", ["snapshot", "project"])
def test_a_too_deeply_nested_config_has_no_run_folder(
    tmp_path: Path, where: str
) -> None:
    deep = "a: " + "[" * 1000 + "]" * 1000 + "\n"
    if where == "project":
        _project_config(tmp_path, "config.yaml", deep)
    snapshot = deep if where == "snapshot" else "run:\n  name: test\n"

    assert run_folder_of(_run(tmp_path, snapshot)) is None


@pytest.mark.parametrize("bomb", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
@pytest.mark.parametrize("where", ["snapshot", "project"])
def test_a_bomb_has_no_run_folder_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, where: str, bomb: str
) -> None:
    if where == "project":
        _project_config(tmp_path, "config.yaml", bomb)
    snapshot = bomb if where == "snapshot" else "run:\n  name: test\n"

    with caplog.at_level(logging.WARNING):
        assert run_folder_of(_run(tmp_path, snapshot)) is None

    assert "does not parse" in caplog.text
