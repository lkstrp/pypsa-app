"""The git hardening the runner appends to a subprocess env."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from runner.plugin.pypsa_app_snapshot import GIT_HARDENING, git_env, hardened_env
from tests.support.git import git
from tests.support.nested_repo import commit_gitlink, plant_uploadpack

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_hardened_env_appends_after_the_callers_entries() -> None:
    env = hardened_env(
        {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "a.b",
            "GIT_CONFIG_VALUE_0": "1",
            "GIT_CONFIG_KEY_1": "c.d",
            "GIT_CONFIG_VALUE_1": "2",
        }
    )

    assert env["GIT_CONFIG_COUNT"] == str(2 + len(GIT_HARDENING))
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == ("a.b", "1")
    assert (env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]) == ("c.d", "2")
    for offset, (key, value) in enumerate(GIT_HARDENING):
        assert env[f"GIT_CONFIG_KEY_{2 + offset}"] == key
        assert env[f"GIT_CONFIG_VALUE_{2 + offset}"] == value


def test_hardened_env_on_an_empty_env_counts_the_hardening() -> None:
    env = hardened_env()

    assert env["GIT_CONFIG_COUNT"] == str(len(GIT_HARDENING))
    assert env["GIT_CONFIG_KEY_2"] == "credential.helper"


def test_hardened_env_does_not_mutate_its_argument() -> None:
    original = {"X": "1"}

    hardened_env(original)

    assert original == {"X": "1"}


def test_a_recursing_fetch_runs_the_planted_uploadpack(tmp_path: Path) -> None:
    # Control for the fixture, a bumped gitlink makes git fetch in `sub`.
    workdir, ahead, marker = (tmp_path / n for n in ("work", "ahead", "marker"))
    workdir.mkdir()
    git("init", "-b", "main", cwd=workdir)
    commit_gitlink(workdir)
    git("clone", str(workdir), str(ahead), cwd=tmp_path)
    git("clone", str(workdir / "sub"), str(ahead / "sub"), cwd=tmp_path)
    git("commit", "--allow-empty", "-m", "bump", cwd=ahead / "sub")
    git("add", "sub", cwd=ahead)
    git("commit", "-m", "bump", cwd=ahead)
    plant_uploadpack(workdir, marker)

    # The fetch in `sub` fails after the command ran, so the exit code is unchecked.
    subprocess.run(
        ["git", "fetch", str(ahead), "main"],
        cwd=workdir,
        capture_output=True,
        check=False,
    )

    assert marker.exists()


def test_git_env_is_the_allowlisted_environment_plus_the_hardening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("HOME", "/home/u")
    monkeypatch.delenv("LC_CTYPE", raising=False)

    env = git_env()

    assert "DATABASE_URL" not in env
    assert "LC_CTYPE" not in env
    assert env["HOME"] == "/home/u"
    assert env["GIT_CONFIG_COUNT"] == str(len(GIT_HARDENING))
