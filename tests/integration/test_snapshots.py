"""Project snapshots end to end: publish, rebuild a wiped workdir, bucket outage."""

import time
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    RUN_TIMEOUT,
    TERMINAL,
    compose_start,
    compose_stop,
    ensure_workflow,
    get_run,
    list_project_files,
    poll_run,
    service_shell,
    submit_run,
    wait_delivered,
)
from tests.support.waiting import wait_for

WARM_RUN_TIMEOUT = 60.0
_PROJECTS_ROOT = "/data/projects"


def _complete(
    api: httpx.Client, project: dict[str, Any], backend_id: str, timeout: float
) -> dict[str, Any]:
    run = submit_run(api, project, backend_id, "config/config.yaml")
    assert poll_run(api, run["id"], until=TERMINAL, timeout=timeout) == "COMPLETED"
    return get_run(api, run["id"])


def test_wiped_workdir_is_rebuilt_from_the_snapshot(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """After the workdir is deleted, a re-run restores it and has nothing to compute."""
    ensure_workflow(api, project)
    first = _complete(api, project, local_backend_id, RUN_TIMEOUT)
    assert first["work"]["jobs_computed"] >= 1, first
    wait_delivered(api, first["id"])

    workdir = f"{_PROJECTS_ROOT}/{project['id']}"
    service_shell("worker", 'rm -rf "$1"', workdir)
    assert service_shell("worker", 'ls "$1" 2>/dev/null || true', workdir) == ""

    second = _complete(api, project, local_backend_id, RUN_TIMEOUT)

    assert second["work"]["up_to_date"] is True, second
    assert second["work"]["jobs_computed"] == 0, second
    assert list_project_files(api, project, "results"), (
        "the restored workdir has no results"
    )


def test_noop_run_on_a_warm_hub_is_quick_and_up_to_date(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    ensure_workflow(api, project)
    first = _complete(api, project, local_backend_id, RUN_TIMEOUT)
    wait_delivered(api, first["id"])

    started = time.monotonic()
    second = _complete(api, project, local_backend_id, WARM_RUN_TIMEOUT)

    assert time.monotonic() - started < WARM_RUN_TIMEOUT
    assert second["work"]["up_to_date"] is True, second


# These stop the bucket, so they are safe only because make test-integration runs
# serially.
@pytest.mark.xdist_group("bucket-outage")
def test_bucket_outage_during_a_run_leaves_it_unpublished_and_blocks_new_runs(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    ensure_workflow(api, project)
    # Sleeps once it has written its first output, so the bucket goes mid-run.
    run = submit_run(api, project, local_backend_id, "config/slow.yaml")
    status = poll_run(api, run["id"], until={"RUNNING"} | TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "RUNNING", get_run(api, run["id"])

    compose_stop("garage")
    try:
        cancelled = api.post(f"/api/v1/runs/{run['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        # The run asks for its publish a moment after the terminal status.
        wait_for(
            lambda: get_run(api, run["id"])["delivery"] == "pending" or None,
            timeout=120.0,
            interval=1.0,
            message=lambda: f"no publish pending: {get_run(api, run['id'])}",
        )

        blocked = api.post(
            "/api/v1/runs/",
            json={
                "project_id": project["id"],
                "configfile": "config/config.yaml",
                "backend_id": local_backend_id,
            },
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["code"] == "delivery_pending", blocked.text
    finally:
        compose_start("garage")

    assert wait_delivered(api, run["id"])["delivery"] == "done"


@pytest.mark.xdist_group("bucket-outage")
def test_bucket_outage_before_launch_fails_the_run(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """The bucket must hold a run's inputs before the run can overwrite them."""
    ensure_workflow(api, project)

    compose_stop("garage")
    try:
        run = submit_run(api, project, local_backend_id, "config/config.yaml")
        status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
        failed = get_run(api, run["id"])
    finally:
        compose_start("garage")

    assert status == "FAILED", failed
    assert "could not be restored from the store" in failed["status_reason"], failed
