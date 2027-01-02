"""The run lifecycle end to end: submit, poll to terminal, read logs and outputs.

These drive the real `local` compute backend against the fixture workflow the compose
test overlay serves, so a green run means the API, worker, backend registry, runner,
pixi, snakemake and shared project tree work together.
"""

import hashlib
import time
from typing import Any
from uuid import uuid4

import httpx
import yaml

from tests.integration.helpers import (
    FIXTURE_WORKFLOW_URL,
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TERMINAL,
    assert_stored_in_tier,
    cache_outcome,
    ensure_workflow,
    list_project_files,
    poll_run,
    read_project_file,
    rule_cached_count,
    run_jobs,
    service_shell,
    submit_run,
)
from tests.support.waiting import wait_for


def test_successful_run_produces_logs_and_outputs(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """The happy path: the fixture workflow completes and leaves its output behind."""
    ensure_workflow(api, project)
    run = submit_run(api, project, local_backend_id, "config/config.yaml")
    # Creation returns as soon as the run flow is submitted and its row
    # inserted, before the worker has picked it up: always QUEUED, never a
    # later status racing in.
    assert run["status"] == "QUEUED"
    assert run["workflow"] == FIXTURE_WORKFLOW_URL
    assert run["project_id"] == project["id"]

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED"

    # Equal and at least 1 proves the logger plugin was discovered, ran inside
    # the workflow's own pixi env, and its job-finished events reached the row
    # through the flow, rather than the run merely finishing regardless.
    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    body = finished.json()
    missing = (
        f"missing job counts on a completed run, plugin probe likely degraded: {body}"
    )
    assert body["total_job_count"] is not None, missing
    assert body["jobs_finished"] is not None, missing
    assert body["total_job_count"] == body["jobs_finished"] >= 1, body

    # Plain text, because the default response is an SSE stream that a blocking
    # GET would sit on.
    logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    # Not merely non-empty, because runner ends every finished job's stream
    # with its status, so a body always arrives. The rule's output path is
    # snakemake itself talking, and it is printed by every version.
    assert "output.txt" in logs.text, logs.text[-2000:]

    # Paths are relative to the project workdir, which is the workflow checkout
    # itself, so the rule's output is listed at `results/output.txt` with no prefix.
    paths = list_project_files(api, project, "results")
    assert "results/output.txt" in paths, paths
    # build_shared's output is a cache symlink rather than a regular file, so its
    # presence here proves the workdir store follows cache symlinks when listing.
    assert "results/shared.txt" in paths, paths

    # The jobs endpoint projects one row per Snakemake job: `per_sample` runs
    # twice (wildcards a/b) and `write_output` once, each COMPLETED with its
    # benchmark TSV parsed into `max_rss_mb`, proving runner's per-job
    # events (including the logger plugin's own `benchmark` event) reached
    # `run_jobs` through the flow rather than only the run's own terminal status.
    jobs = api.get(f"/api/v1/runs/{run['id']}/jobs")
    assert jobs.status_code == 200, jobs.text
    jobs_body = jobs.json()
    per_sample_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "per_sample"]
    assert len(per_sample_jobs) == 2, jobs_body
    sample_wildcards = {job["wildcards"].get("sample") for job in per_sample_jobs}
    assert sample_wildcards == {"a", "b"}, jobs_body
    for job in per_sample_jobs:
        assert job["status"] == "COMPLETED", job
        assert job["max_rss_mb"] is not None, job

    write_output_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "write_output"]
    assert len(write_output_jobs) == 1, jobs_body
    assert write_output_jobs[0]["status"] == "COMPLETED", write_output_jobs[0]


def test_a_run_after_a_change_records_a_commit_of_its_own(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    ensure_workflow(api, project)
    config = read_project_file(api, project, "config/config.yaml")
    assert config.status_code == 200, config.text
    written = api.post(
        f"/api/v1/projects/{project['id']}/workdir/files",
        data={"path": "config/config.yaml"},
        files={"file": ("config.yaml", config.content + b"\n# changed\n")},
    )
    assert written.status_code == 201, written.text

    run = submit_run(api, project, local_backend_id, "config/config.yaml")

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED"
    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    pinned = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert pinned.status_code == 200, pinned.text
    assert finished.json()["git_sha"]
    assert finished.json()["git_sha"] != pinned.json()["workflow_sha"]


def test_run_output_network_is_converted_when_opened_and_names_the_run(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """`config/network.yaml` makes the run write `results/network.nc`, no solved result
    of the model, so `results/network.record` is made once the network is opened.
    """
    ensure_workflow(api, project)
    run = submit_run(api, project, local_backend_id, "config/network.yaml")
    assert poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT) == "COMPLETED"

    last: list[dict[str, Any] | None] = [None]

    def entry_in(*states: str) -> dict[str, Any] | None:
        listing = api.get(f"/api/v1/projects/{project['id']}/networks")
        assert listing.status_code == 200, listing.text
        entry = next(
            (
                e
                for e in listing.json()["data"]
                if e["path"] == "results/network.record"
            ),
            None,
        )
        last[0] = entry
        if entry is not None and entry["state"] in states:
            return entry
        return None

    def wait_until(*states: str) -> dict[str, Any]:
        return wait_for(
            lambda: entry_in(*states),
            timeout=60,
            interval=POLL_INTERVAL,
            message=lambda: f"results/network.record not {states}, last seen {last[0]}",
        )

    entry = wait_until("available", "ready", "failed")
    assert entry["state"] == "available", entry
    assert entry["run_id"] == run["id"], entry

    opened = api.get(
        f"/api/v1/projects/{project['id']}/networks/detail",
        params={"path": "results/network.record"},
    )
    assert opened.status_code == 200, opened.text
    assert opened.json()["state"] == "converting", opened.text

    entry = wait_until("ready", "failed")
    assert entry["state"] == "ready", entry.get("error") or entry
    assert entry["run_id"] == run["id"], entry
    assert entry["source_path"] == "results/network.nc", entry


def test_run_keeps_its_input_list_and_commits_its_config(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """The run's commit holds its folder, and the API lists the data it started on."""
    ensure_workflow(api, project)
    path = f"data/it-{uuid4().hex[:8]}.csv"
    content = f"sample,value\n{uuid4().hex},1\n".encode()
    uploaded = api.post(
        f"/api/v1/projects/{project['id']}/workdir/files",
        data={"path": path},
        files={"file": ("input.csv", content, "text/csv")},
    )
    assert uploaded.status_code == 201, uploaded.text

    run = submit_run(api, project, local_backend_id, "config/config.yaml")
    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED"

    response = api.get(f"/api/v1/runs/{run['id']}/inputs", params={"limit": 10_000})
    assert response.status_code == 200, response.text
    listed = {item["path"]: item for item in response.json()["items"]}
    assert listed[path] == {
        "path": path,
        "size": len(content),
        "hash": hashlib.sha256(content).hexdigest(),
        "reason": None,
    }

    config = api.get(f"/api/v1/runs/{run['id']}/config")
    assert config.status_code == 200, config.text
    folder = f"runs/{run['id']}"
    record_file = read_project_file(api, project, f"{folder}/record.yaml")
    assert record_file.status_code == 200, record_file.text
    record = yaml.safe_load(record_file.text)
    assert record["id"] == run["id"]
    assert {
        item["path"]: (item.get("size"), item.get("sha256"), item.get("reason"))
        for item in record["inputs"]
    } == {
        item["path"]: (item["size"], item["hash"], item["reason"])
        for item in listed.values()
    }

    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    pinned = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert pinned.status_code == 200, pinned.text
    git_sha = finished.json()["git_sha"]
    assert git_sha
    assert git_sha != pinned.json()["workflow_sha"]
    committed = service_shell(
        "worker",
        'git -C "$1" show "$2"',
        f"{_PROJECTS_ROOT}/{project['id']}",
        f"{git_sha}:{folder}/config.yaml",
    )
    assert committed == config.text


def test_failing_run_reaches_a_failed_status(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """`config/fail.yaml` makes the single rule exit 1, which surfaces as FAILED.

    Not CRASHED, because runner's raw ``ERROR`` status (which maps to
    CRASHED) is reserved for a job it could not run at all; any non-zero exit
    code maps to FAILED instead.
    """
    ensure_workflow(api, project)
    run = submit_run(api, project, local_backend_id, "config/fail.yaml")

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "FAILED"

    # FAILED is also what a failed pixi solve or an offline runner looks like,
    # since the wrapper maps every non-zero exit to it. The rule's own message says
    # snakemake really got that far. Its stderr lands in the log because the
    # wrapper redirects the whole run with `> .stdout.log 2>&1`.
    logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    assert "fixture workflow: failing on purpose" in logs.text, logs.text[-2000:]

    # The run's own `failed_job`/`error` summary and the jobs endpoint agree:
    # `write_output` is the one job that failed, both `per_sample` jobs (which
    # have no dependency on it) still ran to completion.
    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert body["error"], body
    failed_job = body["failed_job"]
    assert failed_job is not None, body
    assert failed_job["rule"] == "write_output", failed_job
    assert failed_job["error_message"], failed_job
    # A shell exit pairs no traceback, so the monitor tails the rule's log
    # into the traceback instead, under a root-relative header.
    traceback = failed_job["traceback"] or ""
    assert "== tail of logs/write_output.log" in traceback, failed_job
    assert "fixture workflow: failing on purpose" in traceback, failed_job
    assert failed_job["log_path"] == "logs/write_output.log", failed_job
    job_log = read_project_file(api, project, failed_job["log_path"])
    assert job_log.status_code == 200, job_log.text
    assert "fixture workflow: failing on purpose" in job_log.text, job_log.text

    jobs = api.get(f"/api/v1/runs/{run['id']}/jobs")
    assert jobs.status_code == 200, jobs.text
    jobs_body = jobs.json()
    write_output_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "write_output"]
    assert len(write_output_jobs) == 1, jobs_body
    assert write_output_jobs[0]["status"] == "FAILED", write_output_jobs[0]

    per_sample_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "per_sample"]
    assert len(per_sample_jobs) == 2, jobs_body
    for job in per_sample_jobs:
        assert job["status"] == "COMPLETED", job


def test_run_without_a_workflow_is_rejected(
    api: httpx.Client, local_backend_id: str
) -> None:
    """A project bound to no model has no workflow, so `POST /runs/` refuses the run."""
    created = api.post(
        "/api/v1/projects/", json={"name": f"it-{uuid4().hex[:8]}", "model": None}
    )
    assert created.status_code == 201, created.text
    project = created.json()
    try:
        response = api.post(
            "/api/v1/runs/",
            json={
                "project_id": project["id"],
                "configfile": "config/config.yaml",
                "backend_id": local_backend_id,
            },
        )
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "workflow_not_ready"
    finally:
        api.delete(f"/api/v1/projects/{project['id']}")


# The test stack's exec host paths (compose/compose.yaml): the hub's local cache tier
# is `tier/` under the store (`runner.sitetier.tier_root`), the projects root holds
# the old output-cache root.
_STORE_DIR = "/data/store"
_TIER_ROOT = f"{_STORE_DIR}/tier"
_PROJECTS_ROOT = "/data/projects"
_OLD_OUTPUT_CACHES = [
    f"{_STORE_DIR}/output-cache",
    f"{_TIER_ROOT}/output-cache",
]
_CACHED_OUTPUTS = ["results/shared.txt", "results/shared-run/nested/shared.txt"]


def test_second_project_run_obtains_the_shared_step_from_the_cache(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """A second, unrelated project's `build_shared` job is a between-workflow cache hit.

    `build_shared` has no inputs and no params, so its provenance hash is the
    same for every project filled from this workflow, and runner's
    `site_tier` is a host-persisted, never-reset directory shared by every
    project and every test in this suite. So the first run below only proves
    that `build_shared` is cache-classified at all (`cache` is `"STORED"` the
    very first time anything ever populates the shared cache, `"HIT"`
    thereafter, including here whenever an earlier test in this file already
    warmed it). The second project's run is the one with a guaranteed
    outcome. By the time it starts, the first run above has already left
    `build_shared` cached one way or another, so it always symlinks the file
    back rather than rebuilding it, reporting `cache == "HIT"`, which proves
    runner's `site_tier` is shared across projects rather than
    per-project. `build_shared_run` covers the `run:` job case, where the
    cache hit itself must create `results/shared-run/nested/`, a parent
    directory nothing else makes in the fresh workdir. `per_sample` is not a
    cached rule, so its rows carry `cache is None` in both runs, and every job
    row carries the logger plugin's own `reason` text.

    Both runs go through the `pypsa-app` storage plugin with the store as the
    local tier: each cached output is a link to a blob in `objects/` with a
    pointer in `index/`, and nothing lands in an old `output-cache/`.
    """
    ensure_workflow(api, project)
    first_run = submit_run(api, project, local_backend_id, "config/config.yaml")
    first_status = poll_run(api, first_run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert first_status == "COMPLETED"

    first_jobs_body = run_jobs(api, first_run["id"])
    first_outcome = cache_outcome(first_jobs_body, "build_shared")
    assert first_outcome in {"STORED", "HIT"}, first_jobs_body
    for job in first_jobs_body["jobs"]:
        assert job["reason"], job
        if job["rule"] == "per_sample":
            assert job["cache"] is None, job
    expected_first_cached = 1 if first_outcome == "HIT" else 0
    assert (
        rule_cached_count(first_jobs_body, "build_shared") == expected_first_cached
    ), first_jobs_body

    response = api.post("/api/v1/projects/", json={"name": f"it-{uuid4().hex[:8]}"})
    assert response.status_code == 201, response.text
    second_project = response.json()
    try:
        ensure_workflow(api, second_project)
        second_run = submit_run(
            api, second_project, local_backend_id, "config/config.yaml"
        )
        status = poll_run(api, second_run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
        assert status == "COMPLETED"

        second_jobs_body = run_jobs(api, second_run["id"])
        for rule in ("build_shared", "build_shared_run"):
            assert cache_outcome(second_jobs_body, rule) == "HIT", second_jobs_body
        for job in second_jobs_body["jobs"]:
            assert job["reason"], job
            if job["rule"] == "per_sample":
                assert job["cache"] is None, job
        assert rule_cached_count(second_jobs_body, "build_shared") == 1, (
            second_jobs_body
        )
        assert_stored_in_tier(
            "exec-host",
            _TIER_ROOT,
            [
                f"{_PROJECTS_ROOT}/{p['id']}/{output}"
                for p in (project, second_project)
                for output in _CACHED_OUTPUTS
            ],
            _OLD_OUTPUT_CACHES,
        )

        paths = list_project_files(api, second_project, "results")
        assert "results/shared.txt" in paths, paths

        content = read_project_file(api, second_project, "results/shared.txt")
        assert content.status_code == 200, content.text
        assert "fixture workflow: shared step" in content.text, content.text

        # A run: job's cache hit must create the missing parent directory.
        content = read_project_file(
            api, second_project, "results/shared-run/nested/shared.txt"
        )
        assert content.status_code == 200, content.text
        assert "fixture workflow: shared run step" in content.text, content.text
    finally:
        try:
            api.delete(f"/api/v1/projects/{second_project['id']}")
        except httpx.HTTPError:
            pass


def test_second_run_on_the_same_project_stays_queued_until_the_first_frees_it(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """A run waiting on its project's run lock stays QUEUED and alive, not starved.

    Run A (`config/slow.yaml`) holds the project's run lock for 600s once
    running (`slow_step`'s sleep, comfortably longer than the sampling window
    below). Run B, submitted on the *same* project while A is running, cannot
    take the lock. Sampled every 2s for 30s, spanning some thirty of the
    stack's reconcile ticks (`PYPSA_APP_RUNS_SYNC_INTERVAL=1.0` in
    `compose/compose.test.yaml`), it must read QUEUED every time rather than
    the reconciler promoting it to RUNNING regardless or failing it outright.
    Cancelling A frees the lock, and B then runs the fixture workflow to
    completion on its own, proving the wait was real rather than a dead end.
    """
    ensure_workflow(api, project)
    run_a = submit_run(api, project, local_backend_id, "config/slow.yaml")
    status_a = poll_run(
        api, run_a["id"], until={"RUNNING"} | TERMINAL, timeout=RUN_TIMEOUT
    )
    assert status_a == "RUNNING", status_a

    run_b = submit_run(api, project, local_backend_id, "config/config.yaml")

    sample_interval = 2.0
    sample_count = 15  # 15 * 2s = 30s, spanning some thirty 1s reconcile ticks.
    for _ in range(sample_count):
        response = api.get(f"/api/v1/runs/{run_b['id']}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "QUEUED", body
        time.sleep(sample_interval)

    cancelled = api.post(f"/api/v1/runs/{run_a['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text

    status_b = poll_run(api, run_b["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status_b == "COMPLETED", status_b
