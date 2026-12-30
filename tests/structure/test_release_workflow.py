"""Release publishes only commits on `main`, and only the newest tag moves `latest`."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from tests.structure.walker import REPO_ROOT

if TYPE_CHECKING:
    from pathlib import Path

RELEASE = REPO_ROOT / ".github" / "workflows" / "release-docker.yaml"
LATEST = (
    "type=raw,value=latest,enable="
    "${{ github.event_name == 'push' && steps.newest.outputs.latest == 'true' }}"
)


@pytest.fixture(scope="module")
def jobs() -> dict[str, Any]:
    return yaml.safe_load(RELEASE.read_text(encoding="utf-8"))["jobs"]


def _index(steps: list[dict[str, Any]], needle: str) -> int:
    (found,) = [i for i, s in enumerate(steps) if needle in s.get("run", "")]
    return found


def test_every_publish_job_needs_the_version_job(jobs: dict[str, Any]) -> None:
    publishers = {name: job for name, job in jobs.items() if name != "version"}
    assert publishers
    assert [n for n, j in publishers.items() if "version" != j.get("needs")] == []
    # A status function in `if` would publish past a failed check.
    assert [n for n, j in publishers.items() if "if" in j] == []


def test_the_version_job_only_reads(jobs: dict[str, Any]) -> None:
    assert jobs["version"]["permissions"] == {"contents": "read"}


def test_the_ancestor_check_precedes_the_version(jobs: dict[str, Any]) -> None:
    steps = jobs["version"]["steps"]
    check = _index(steps, "git merge-base --is-ancestor HEAD origin/main")
    assert check < _index(steps, "setuptools_scm")
    assert steps[0]["with"]["fetch-depth"] == 0
    assert "if" not in steps[check]
    assert "continue-on-error" not in steps[check]


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True)


@pytest.mark.parametrize("on_main", [True, False], ids=["on-main", "off-main"])
def test_the_ancestor_check_fails_off_main(
    jobs: dict[str, Any], tmp_path: Path, *, on_main: bool
) -> None:
    steps = jobs["version"]["steps"]
    script = steps[_index(steps, "merge-base")]["run"]
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    if not on_main:
        _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "branch")

    result = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert (result.returncode == 0) is on_main
    assert ("::error::" in result.stdout) is not on_main


def test_only_a_push_of_the_newest_tag_moves_latest(jobs: dict[str, Any]) -> None:
    metas = [
        step["with"]
        for job in jobs.values()
        for step in job["steps"]
        if step.get("uses", "").startswith("docker/metadata-action@")
    ]
    assert len(metas) == 3
    for meta in metas:
        assert meta["flavor"].split() == ["latest=false"]
        assert [t for t in meta["tags"].split("\n") if "latest" in t] == [LATEST]


@pytest.mark.parametrize("job", ["push-image", "push-console"])
@pytest.mark.parametrize(
    ("tag", "newest"),
    [("v2026.10.0", True), ("v2026.10.0-alpha", False), ("v2026.9.0", False)],
)
def test_only_the_highest_version_tag_is_newest(
    jobs: dict[str, Any], tmp_path: Path, job: str, tag: str, *, newest: bool
) -> None:
    (script,) = [s["run"] for s in jobs[job]["steps"] if s.get("id") == "newest"]
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "remote", "add", "origin", str(tmp_path))
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "base")
    for name in ("v2026.10.0", "v2026.10.0-alpha", "v2026.9.0"):
        _git(tmp_path, "tag", name)
    output = tmp_path / "output"

    subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "GITHUB_REF": f"refs/tags/{tag}",
            "GITHUB_OUTPUT": str(output),
        },
        check=True,
    )

    assert output.read_text(encoding="utf-8") == f"latest={str(newest).lower()}\n"


@pytest.mark.parametrize("job", ["push-image", "push-console"])
def test_a_failed_tag_lookup_fails_the_step(
    jobs: dict[str, Any], tmp_path: Path, job: str
) -> None:
    (script,) = [s["run"] for s in jobs[job]["steps"] if s.get("id") == "newest"]
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "remote", "add", "origin", str(tmp_path / "missing"))
    output = tmp_path / "output"

    result = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "GITHUB_REF": "refs/tags/v2026.10.0",
            "GITHUB_OUTPUT": str(output),
        },
        check=False,
    )

    assert result.returncode != 0
    assert not output.exists()
