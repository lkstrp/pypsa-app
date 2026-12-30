from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.workdir.folders import inside_repository

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("entry", ["directory", "gitfile"])
def test_a_folder_below_a_git_entry_is_inside_a_repository(
    tmp_path: Path, entry: str
) -> None:
    folder = tmp_path / "repo" / "sub" / "folder"
    folder.mkdir(parents=True)
    git_entry = tmp_path / "repo" / ".git"
    if entry == "directory":
        git_entry.mkdir()
    else:
        git_entry.write_text("gitdir: elsewhere\n")

    assert inside_repository(folder)


def test_a_folders_own_git_entry_is_not_a_surrounding_repository(
    tmp_path: Path,
) -> None:
    (tmp_path / ".git").mkdir()

    assert not inside_repository(tmp_path)
