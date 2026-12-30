"""Checks gates the merge queue through a fixed set of check names.

The ruleset lists `REQUIRED` by check name, so renaming a job or letting one
vanish from the merge queue breaks merging. The pytest suite is sharded behind
a fan-in job so the required name `Pytest` survives a change of shard count.
A push to main publishes the images and seeds the pixi caches the queue restores.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from runner.pixi import PIXI_VERSION
from tests.structure.walker import REPO_ROOT

if TYPE_CHECKING:
    from pathlib import Path

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CHECKS = WORKFLOWS / "checks.yaml"
RELEASE = WORKFLOWS / "release-docker.yaml"
COMPOSE = REPO_ROOT / "compose"
FORGEJO_CHECKS = REPO_ROOT / ".forgejo" / "workflows" / "checks.yml"

# Job id -> the check name the ruleset lists. `integration` renders its matrix
# stack, and `fakellm` is the one leg every event runs.
REQUIRED = {
    "lint": "Pre-commit + Mypy",
    "compose": "Compose config",
    "frontend": "Frontend",
    "console": "Console",
    "pytest": "Pytest",
    "kvm": "Sandbox (KVM)",
    "integration": "Integration (fakellm)",
}
# The legs beyond fakellm, required too and run by the merge queue alone.
QUEUE_STACKS = ["kvm", "slurm", "slurm-local"]
# Jobs that skip a push to main, because the merge queue ran them on that SHA.
PR_TIER = {
    "lint",
    "compose",
    "frontend",
    "console",
    "pytest",
    "pytest-shard",
    "kvm",
    "integration",
}


def _load(path: Any) -> dict[Any, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    return _load(CHECKS)


@pytest.fixture(scope="module")
def release() -> dict[Any, Any]:
    return _load(RELEASE)


def _needs(job: dict[Any, Any]) -> set[str]:
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _push_only(job: dict[Any, Any]) -> bool:
    return "== 'push'" in str(job.get("if", ""))


def test_every_pr_job_is_required_or_feeds_a_required_job(
    workflow: dict[Any, Any],
) -> None:
    jobs = workflow["jobs"]
    needed = set().union(*(_needs(jobs[name]) for name in REQUIRED))
    orphans = [
        name
        for name, job in jobs.items()
        if not _push_only(job) and name not in REQUIRED and name not in needed
    ]
    assert orphans == []


def test_required_names_match_the_jobs(workflow: dict[Any, Any]) -> None:
    jobs = workflow["jobs"]
    names = {name: jobs[name]["name"] for name in REQUIRED}
    names["integration"] = names["integration"].replace(
        "${{ matrix.stack }}", "fakellm"
    )
    assert names == REQUIRED


# The upstream GitHub mirror ships without `.forgejo/`.
@pytest.mark.skipif(not FORGEJO_CHECKS.exists(), reason="no Forgejo workflows")
def test_the_forgejo_console_job_matches_the_github_check_name() -> None:
    jobs = _load(FORGEJO_CHECKS)["jobs"]
    assert jobs["console"]["name"] == REQUIRED["console"]


def test_pytest_fans_in_over_the_shards(workflow: dict[Any, Any]) -> None:
    jobs = workflow["jobs"]
    assert _needs(jobs["pytest"]) == {"pytest-shard"}
    assert "always()" in jobs["pytest"]["if"]
    shard = jobs["pytest-shard"]
    assert shard["strategy"]["matrix"]["shard"] == [1, 2, 3, 4, 5]
    assert shard["strategy"]["fail-fast"] is False
    assert shard["timeout-minutes"] == 30


def test_the_merge_queue_runs_every_integration_leg(workflow: dict[Any, Any]) -> None:
    stacks = workflow["jobs"]["integration"]["strategy"]["matrix"]["stack"]
    queue_legs = stacks.split("merge_group")[1].split("fromJSON('")[1]
    for stack in ["fakellm", *QUEUE_STACKS]:
        assert f'"{stack}"' in queue_legs


def test_push_images_publish_on_main(workflow: dict[Any, Any]) -> None:
    job = workflow["jobs"]["push-images"]
    assert _needs(job) == {"version"}
    assert "github.event_name == 'push'" in job["if"]
    assert job["permissions"] == {"contents": "read", "packages": "write"}


def test_the_version_job_only_reads_and_runs_on_main(
    workflow: dict[Any, Any],
) -> None:
    jobs = workflow["jobs"]
    assert jobs["version"]["permissions"] == {"contents": "read"}
    assert jobs["version"]["if"] == jobs["push-images"]["if"]


def _steps_using(job: dict[Any, Any], action: str) -> list[dict[Any, Any]]:
    return [s for s in job["steps"] if str(s.get("uses", "")).startswith(action + "@")]


def test_push_images_publish_attestations(workflow: dict[Any, Any]) -> None:
    builds = _steps_using(workflow["jobs"]["push-images"], "docker/build-push-action")
    assert len(builds) == 3
    for step in builds:
        assert step["with"]["provenance"] == "mode=max", step["name"]
        assert step["with"]["sbom"] is True, step["name"]


def test_only_the_tip_of_main_moves_the_main_tag(workflow: dict[Any, Any]) -> None:
    # An older push run can finish after a newer one and must not move
    # `main` back.
    steps = workflow["jobs"]["push-images"]["steps"]
    ids = [s.get("id") for s in steps]
    metas = _steps_using(workflow["jobs"]["push-images"], "docker/metadata-action")
    assert "tip" in ids
    assert ids.index("tip") < min(steps.index(m) for m in metas)
    tip = steps[ids.index("tip")]
    assert "git ls-remote origin refs/heads/main" in tip["run"]
    assert "GITHUB_SHA" in tip["run"]
    assert len(metas) == 3
    for step in metas:
        tags = step["with"]["tags"]
        assert (
            "type=raw,value=main,enable=${{ steps.tip.outputs.latest == 'true' }}"
            in tags
        )
        assert "type=sha,prefix=" in tags
        assert "type=raw,value=main\n" not in tags


def test_a_push_to_main_is_never_cancelled(workflow: dict[Any, Any]) -> None:
    # A later merge must not cancel or replace an earlier push run before it
    # publishes that commit's image, so each push gets a group of its own.
    group = workflow["concurrency"]["group"]
    assert "github.event_name == 'push' && github.sha" in group


def test_pr_tier_jobs_skip_a_push(workflow: dict[Any, Any]) -> None:
    missing = [
        name
        for name in sorted(PR_TIER)
        if "github.event_name != 'push'" not in str(workflow["jobs"][name].get("if"))
    ]
    assert missing == []


@pytest.mark.parametrize("path", [CHECKS, RELEASE], ids=lambda p: p.name)
def test_no_stale_registry_or_runner_references(path: Any) -> None:
    text = path.read_text(encoding="utf-8")
    assert "ghcr.io/lkslab" not in text
    assert "blacksmith" not in text.lower()


def test_release_runs_on_tags_and_dispatch_only(release: dict[Any, Any]) -> None:
    triggers = release.get("on", release.get(True))
    assert set(triggers) == {"push", "workflow_dispatch"}
    assert triggers["push"] == {"tags": ["v*"]}


def test_lint_fails_on_stale_api_types(workflow: dict[Any, Any]) -> None:
    runs = [str(step.get("run", "")) for step in workflow["jobs"]["lint"]["steps"]]
    drift = [
        run
        for run in runs
        if "make api-types" in run
        and "git diff --exit-code" in run
        and "git ls-files --error-unmatch" in run
        and "openapi.json" in run
        and "frontend/app/src/lib/api/schema.d.ts" in run
    ]
    assert drift


def _named_step(job: dict[Any, Any], name: str) -> dict[Any, Any]:
    return next(s for s in job["steps"] if s.get("name") == name)


def _slurm_cache_bind() -> tuple[str, str]:
    """Return the repo-relative source and the container target of the cache bind."""
    volumes = _load(COMPOSE / "compose.slurm.yaml")["services"]["slurm"]["volumes"]
    bind = next(v for v in volumes if "pixi-cache" in v)
    source, target = bind.split(":")
    return source.removeprefix("../"), target


def test_the_slurm_backends_install_from_the_cache_ci_saves(
    workflow: dict[Any, Any],
) -> None:
    source, target = _slurm_cache_bind()
    backends = _load(COMPOSE / "backends.slurm.yaml")["backends"]
    assert {b["name"]: b.get("pixi_cache_dir") for b in backends} == {
        "slurm": target,
        "slurm-noprofile": target,
    }
    step = _named_step(
        workflow["jobs"]["integration"], "Cache slurm fixture pixi packages"
    )
    assert step["with"]["path"] == source


def test_the_restored_slurm_cache_belongs_to_the_cluster_user(
    workflow: dict[Any, Any],
) -> None:
    source, _ = _slurm_cache_bind()
    step = _named_step(
        workflow["jobs"]["integration"],
        "Own the bind sources as the image's appuser",
    )
    assert f"sudo chown -R 1000:1000 {source}\n" in step["run"]


def _cache_keys(steps: list[dict[Any, Any]]) -> set[tuple[str, str]]:
    return {(s["with"]["path"], s["with"]["key"]) for s in steps}


def test_only_a_push_to_main_seeds_the_pixi_caches(workflow: dict[Any, Any]) -> None:
    job = workflow["jobs"]["seed-pixi-cache"]
    assert job["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    commands = " ".join(str(s.get("run", "")) for s in job["steps"])
    assert "make test-integration" not in commands
    assert "make test-stack-up" not in commands


def test_the_seeded_caches_are_the_ones_integration_restores(
    workflow: dict[Any, Any],
) -> None:
    integration = workflow["jobs"]["integration"]
    restored = _cache_keys(
        [
            _named_step(integration, "Cache pixi packages"),
            _named_step(integration, "Cache slurm fixture pixi packages"),
        ]
    )
    job = workflow["jobs"]["seed-pixi-cache"]
    for action in ("actions/cache/restore", "actions/cache/save"):
        (step,) = _steps_using(job, action)
        ((path, key),) = _cache_keys([step])
        assert path == "${{ matrix.path }}"
        assert {
            (leg["path"], key.replace("${{ matrix.prefix }}", leg["prefix"]))
            for leg in job["strategy"]["matrix"]["include"]
        } == restored, action


def test_a_seeded_lockfile_skips_the_install(workflow: dict[Any, Any]) -> None:
    steps = workflow["jobs"]["seed-pixi-cache"]["steps"]
    (lookup,) = _steps_using(
        workflow["jobs"]["seed-pixi-cache"], "actions/cache/restore"
    )
    assert lookup["with"]["lookup-only"] is True
    assert "restore-keys" not in lookup["with"]
    after = steps[steps.index(lookup) + 1 :]
    guard = f"steps.{lookup['id']}.outputs.cache-hit != 'true'"
    assert len(after) == 3
    assert [s.get("if") for s in after] == [guard] * 3


def test_the_pixi_checksum_names_the_pinned_version() -> None:
    pins = re.findall(
        r"^\s*PIXI_SHA256: [0-9a-f]{64}  # (\S+)$",
        CHECKS.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    assert pins == [PIXI_VERSION]


def test_a_tarball_off_its_checksum_is_never_unpacked(
    workflow: dict[Any, Any], tmp_path: Path
) -> None:
    step = _named_step(workflow["jobs"]["seed-pixi-cache"], "Install pixi")
    calls = tmp_path / "calls"
    stubs = (
        'curl() { echo "curl $*" >> "$CALLS"; '
        'while [ "$1" != -o ]; do shift; done; echo tampered > "$2"; }\n'
        'sudo() { echo "sudo $*" >> "$CALLS"; }\n'
    )
    result = subprocess.run(
        ["bash", "-e", "-c", stubs + step["run"]],
        cwd=REPO_ROOT,
        env={
            "PATH": os.environ["PATH"],
            "CALLS": str(calls),
            "RUNNER_TEMP": str(tmp_path),
            **step["env"],
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "FAILED" in result.stdout
    (download,) = calls.read_text().splitlines()
    assert f"/v{PIXI_VERSION}/" in download


def _playwright_output_dirs() -> set[str]:
    config = (REPO_ROOT / "e2e" / "playwright.config.ts").read_text(encoding="utf-8")
    found = re.findall(r'(?:outputDir|outputFolder): "([^"]+)"', config)
    assert len(found) == 2
    return {name.rstrip("/") for name in found}


def test_a_failed_integration_job_uploads_the_playwright_output(
    workflow: dict[Any, Any],
) -> None:
    step = _named_step(workflow["jobs"]["integration"], "Upload the Playwright output")
    assert step["if"] == "failure()"
    assert "${{ matrix.stack }}" in step["with"]["name"]
    assert set(step["with"]["path"].split()) == {
        "e2e/journeys-output",
        *(f"e2e/{name}" for name in _playwright_output_dirs()),
    }


@pytest.mark.parametrize(
    "present", [[], ["test-results"], ["playwright-report", "test-results"]], ids=len
)
def test_the_journeys_output_survives_the_map_scenes(
    workflow: dict[Any, Any], tmp_path: Path, present: list[str]
) -> None:
    job = workflow["jobs"]["integration"]
    names = [s.get("name") for s in job["steps"]]
    at = names.index("Set the browser journeys output aside")
    assert names[at - 1 : at + 2 : 2] == ["Run browser journeys", "Run map scenes"]
    step = job["steps"][at]
    assert step["if"] == "failure() && matrix.stack == 'fakellm'"
    assert step["working-directory"] == "e2e"

    assert set(present) <= _playwright_output_dirs()
    for name in present:
        (tmp_path / name).mkdir()
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, check=True)
    assert [p.name for p in tmp_path.iterdir()] == ["journeys-output"]
    assert sorted(p.name for p in (tmp_path / "journeys-output").iterdir()) == present
