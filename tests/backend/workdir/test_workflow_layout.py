"""parse_layout: the workflow's declared workdir-layout.yaml, as pure text parsing."""

import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir.layout import (
    LAYOUT_FILE,
    parse_layout,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.tree import read_workflow_layout
from tests.support.settings import settings_override
from tests.support.yaml_bombs import YAML_BOMBS


@pytest.mark.parametrize(
    ("text", "keep"),
    [
        ("", []),
        ("keep:\n  - /resources/\n  - /cutouts/\n", ["/resources/", "/cutouts/"]),
    ],
    ids=["empty-file", "keep"],
)
def test_keep_is_read(text: str, keep: list[str]) -> None:
    assert parse_layout(text).keep == keep


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("keep: [unclosed", "workdir-layout.yaml is not valid YAML"),
        ("- a\n- b\n", "workdir-layout.yaml must be a mapping"),
        ("pul: [a]\n", "workdir-layout.yaml: unknown key 'pul'"),
        ("pull: [a]\n", "workdir-layout.yaml: unknown key 'pull'"),
        ("keep: [a, 3]\n", "workdir-layout.yaml: 'keep' must be a list of strings"),
    ],
)
def test_malformed_file_is_a_422_naming_the_file_and_key(
    text: str, detail: str
) -> None:
    with pytest.raises(UnprocessableError) as exc:
        parse_layout(text)

    assert exc.value.status_code == 422
    assert exc.value.detail == detail


@pytest.fixture
def workdir(tmp_path: Path) -> tuple[Project, Path]:
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    project = Project(id=uuid.uuid4(), name="p")
    root = project_dir(project)
    root.mkdir(parents=True)
    return project, root


def test_absent_layout_file_reads_as_none(workdir: tuple[Project, Path]) -> None:
    project, _ = workdir

    assert read_workflow_layout(project) is None


def test_present_layout_file_is_parsed(workdir: tuple[Project, Path]) -> None:
    project, root = workdir
    (root / LAYOUT_FILE).write_text("keep: [a]\n")

    layout = read_workflow_layout(project)

    assert layout is not None
    assert layout.keep == ["a"]


def _plant_non_utf8(root: Path) -> None:
    (root / LAYOUT_FILE).write_bytes(b"\xff\xfe\x00bad")


def _plant_directory(root: Path) -> None:
    (root / LAYOUT_FILE).mkdir()


@pytest.mark.parametrize(
    ("plant", "detail"),
    [
        (_plant_non_utf8, "workdir-layout.yaml is not valid UTF-8"),
        (_plant_directory, "workdir-layout.yaml cannot be read"),
    ],
    ids=["non-utf8", "directory"],
)
def test_an_unreadable_layout_file_is_a_422(
    workdir: tuple[Project, Path], plant, detail: str
) -> None:
    project, root = workdir
    plant(root)

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422
    assert exc.value.detail == detail


def test_layout_symlink_escaping_the_workdir_is_a_422_and_not_read(
    workdir: tuple[Project, Path], tmp_path: Path
) -> None:
    project, root = workdir
    outside = tmp_path / "secret.yaml"
    outside.write_text("SECRET_KEY: 1\n")
    (root / LAYOUT_FILE).symlink_to(outside)

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422
    assert "SECRET_KEY" not in exc.value.detail
    assert str(tmp_path) not in exc.value.detail


@pytest.mark.parametrize("target", [".git/config", "missing.yaml"])
def test_layout_symlink_to_a_hidden_or_dangling_target_is_a_422(
    workdir: tuple[Project, Path], target: str
) -> None:
    project, root = workdir
    (root / ".git").mkdir(exist_ok=True)
    (root / ".git" / "config").write_text("keep: [a]\n")
    (root / LAYOUT_FILE).symlink_to(root / target)

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422


@pytest.mark.parametrize("bomb", YAML_BOMBS)
def test_a_bomb_as_layout_file_is_a_422(
    workdir: tuple[Project, Path], bomb: str
) -> None:
    project, root = workdir
    (root / LAYOUT_FILE).write_text(YAML_BOMBS[bomb])

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.detail.startswith("workdir-layout.yaml: ")
    assert "unknown key" not in exc.value.detail


def test_a_layout_file_over_64_kib_is_a_422(workdir: tuple[Project, Path]) -> None:
    project, root = workdir
    (root / LAYOUT_FILE).write_text("keep: [a]\n" + "#" * (65 * 1024))

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.detail == (
        "workdir-layout.yaml: the YAML is too large: more than 65536 bytes"
    )
