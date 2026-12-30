"""A job holding a write token installs nothing, and no job env holds a secret."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from tests.structure.walker import REPO_ROOT

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))

INSTALLER = re.compile(
    r"""
    \bpip3?(?:\s+-\S+)*\s+install\b
    | \buv\s+pip\b
    | \buv\s+run\b[^\n;&|]*\s--with\b
    | \buvx\b
    | \bnpm\b
    | \bnpx\b
    | \b(?:curl|wget)\b[^\n]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:\S*/)?(?:ba|da|z)?sh\b
    """,
    re.VERBOSE,
)

# A comparison hands on a boolean, not the secret.
PRESENCE = re.compile(r"\$\{\{\s*secrets\.\w+\s*[!=]=\s*'[^']*'\s*\}\}")


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _writes(permissions: Any) -> bool:
    # No block at either level leaves the token at the repository default.
    if permissions is None or permissions == "write-all":
        return True
    return isinstance(permissions, dict) and "write" in permissions.values()


def _runs(steps: list[dict[str, Any]], root: Path) -> Iterator[str]:
    for step in steps:
        if "run" in step:
            yield step["run"]
        uses = str(step.get("uses", ""))
        if uses.startswith("./"):
            (action,) = (root / uses).glob("action.y*ml")
            yield from _runs(yaml.safe_load(action.read_text())["runs"]["steps"], root)


def _offenders(workflow: dict[str, Any], root: Path = REPO_ROOT) -> list[str]:
    return [
        name
        for name, job in workflow["jobs"].items()
        if _writes(job.get("permissions", workflow.get("permissions")))
        and any(
            INSTALLER.search(re.sub(r"\\\n\s*", " ", run))
            for run in _runs(job.get("steps", []), root)
        )
    ]


def _workflow(run: str, **job: Any) -> dict[str, Any]:
    job.setdefault("permissions", {"packages": "write"})
    return {"jobs": {"publish": {"steps": [{"run": run}], **job}}}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_job_with_a_write_token_runs_an_installer(path: Path) -> None:
    assert _offenders(_load(path)) == []


@pytest.mark.parametrize(
    "run",
    [
        "pip install setuptools-scm",
        "/tmp/env/bin/pip install --quiet setuptools-scm",
        "python -m pip --quiet install x",
        "uv pip install x",
        "uv run --with setuptools-scm python -m setuptools_scm",
        "uv run --quiet \\\n  --with x cmd",
        "uvx ruff check",
        "npm ci",
        "npx vite build",
        "curl -fsSL https://pixi.sh/install.sh | bash",
        "wget -qO- https://example.com/i.sh | sudo -E sh",
        "curl -fsSL https://example.com/i.sh \\\n  | /bin/sh",
    ],
)
def test_the_lint_catches_each_installer(run: str) -> None:
    assert _offenders(_workflow(run)) == ["publish"]


@pytest.mark.parametrize(
    "run",
    [
        "uv run --locked --only-group version python -m setuptools_scm",
        "curl -fsSL https://example.com/x.tar.gz | sudo tar -xz",
        "curl -fsSL https://example.com/x | sha256sum -c",
    ],
)
def test_the_lint_passes_what_installs_nothing_unpinned(run: str) -> None:
    assert _offenders(_workflow(run)) == []


@pytest.mark.parametrize(
    ("top", "job", "writes"),
    [
        (None, None, True),
        (None, "write-all", True),
        ({"contents": "write"}, None, True),
        ({"contents": "write"}, {"contents": "read"}, False),
        ({"contents": "read"}, None, False),
        ({}, None, False),
        (None, "read-all", False),
    ],
)
def test_the_lint_reads_the_effective_permissions(
    top: Any, job: Any, *, writes: bool
) -> None:
    workflow: dict[str, Any] = {"jobs": {"publish": {"steps": [{"run": "npm ci"}]}}}
    if top is not None:
        workflow["permissions"] = top
    if job is not None:
        workflow["jobs"]["publish"]["permissions"] = job
    assert _offenders(workflow) == (["publish"] if writes else [])


def test_the_lint_reads_local_composite_actions(tmp_path: Path) -> None:
    for name, step in {
        "outer": {"uses": "./inner"},
        "inner": {"run": "npm ci", "shell": "bash"},
    }.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "action.yaml").write_text(
            yaml.safe_dump({"runs": {"using": "composite", "steps": [step]}})
        )
    workflow = _workflow("true")
    workflow["jobs"]["publish"]["steps"].append({"uses": "./outer"})
    assert _offenders(workflow, tmp_path) == ["publish"]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_workflow_or_job_env_passes_a_secret_through(path: Path) -> None:
    workflow = _load(path)
    scopes = [workflow, *workflow["jobs"].values()]
    assert [
        value
        for scope in scopes
        for value in map(str, scope.get("env", {}).values())
        if "secrets" in PRESENCE.sub("", value)
    ] == []


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_the_codecov_token_goes_to_codecov_steps_only(path: Path) -> None:
    workflow = _load(path)
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("codecov/"):
                step.pop("with", None)
    assert "secrets.CODECOV_TOKEN" not in PRESENCE.sub("", yaml.safe_dump(workflow))


def test_every_codecov_upload_runs_when_the_token_is_set() -> None:
    jobs = _load(REPO_ROOT / ".github" / "workflows" / "checks.yaml")["jobs"]
    uploads = [
        (name, step["uses"].split("@")[0], job["env"].get("HAS_CODECOV"), step["if"])
        for name, job in jobs.items()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("codecov/")
    ]
    present = "${{ secrets.CODECOV_TOKEN != '' }}"
    condition = "${{ !cancelled() && env.HAS_CODECOV == 'true' }}"
    assert uploads == [
        ("frontend", "codecov/codecov-action", present, condition),
        ("pytest-shard", "codecov/codecov-action", present, condition),
        ("pytest-shard", "codecov/test-results-action", present, condition),
    ]
