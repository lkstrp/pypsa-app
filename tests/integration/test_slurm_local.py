"""A local-mode hub with no bucket, round-tripping through the fixture cluster.

Runs against `STACK=slurm-local` (`compose/compose.slurm-local.yaml`): the hub sends
the registered checkout to the cluster and brings back what the run changed. The
checkout outlives the test, so each run starts from a stale output and is forced.
"""

import contextlib
import uuid
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    FIXTURE_CHECKOUT_PATH,
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TERMINAL,
    list_project_files,
    poll_run,
    read_project_file,
    register_fixture_checkout,
    run_jobs,
    service_shell,
    submit_run,
    wait_delivered,
)
from tests.support.waiting import wait_for

# `slurm_local_backend_id` is a conftest fixture, resolved by its parameter name.

pytestmark = pytest.mark.slurm_local

_OUTPUT = "results/output.txt"
# What the fixture's `write_output` rule writes.
_RESULT = b"fixture workflow ok\n"


def _upload(
    api: httpx.Client, project: dict[str, Any], path: str, content: bytes
) -> None:
    response = api.post(
        f"/api/v1/projects/{project['id']}/workdir/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], content)},
    )
    assert response.status_code == 201, response.text


def _make_output_stale(api: httpx.Client, project: dict[str, Any]) -> None:
    _upload(api, project, _OUTPUT, f"stale {uuid.uuid4().hex}\n".encode())


def _read_output(api: httpx.Client, project: dict[str, Any]) -> bytes:
    opened = read_project_file(api, project, _OUTPUT, as_="download")
    assert opened.status_code == 200, opened.text
    return opened.content


def _complete_run(
    api: httpx.Client, project: dict[str, Any], backend_id: str
) -> dict[str, Any]:
    """Submit a run, wait for COMPLETED and for its files to land, return the run."""
    run = submit_run(
        api, project, backend_id, "config/config.yaml", snakemake_args=["--forceall"]
    )
    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    if status != "COMPLETED":
        got = api.get(f"/api/v1/runs/{run['id']}").json()
        log = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
        pytest.fail(f"{status}: {got.get('status_reason')}\n{log.text[-3000:]}")
    return wait_delivered(api, run["id"])


def _wait_output_written(api: httpx.Client, run_id: str) -> None:
    """Wait until the run's `write_output` job is done while the run goes on."""

    def written() -> bool | None:
        jobs = run_jobs(api, run_id)["jobs"]
        if any(
            j["rule"] == "write_output" and j["status"] == "COMPLETED" for j in jobs
        ):
            return True
        run = api.get(f"/api/v1/runs/{run_id}").json()
        if run["status"] in TERMINAL:
            pytest.fail(f"run {run_id} ended early: {run}")
        return None

    wait_for(
        written,
        timeout=RUN_TIMEOUT,
        interval=POLL_INTERVAL,
        message=lambda: f"run {run_id} never finished write_output",
    )


def test_local_runs_bring_results_back_and_keep_an_edit_made_meanwhile(
    api: httpx.Client, slurm_local_backend_id: str
) -> None:
    project = register_fixture_checkout(api)
    try:
        _check_results_arrive(api, project, slurm_local_backend_id)
        _check_edit_survives(api, project, slurm_local_backend_id)
    finally:
        api.delete(f"/api/v1/projects/{project['id']}")


def _check_results_arrive(
    api: httpx.Client, project: dict[str, Any], backend_id: str
) -> None:
    # Twice, as the second run goes into a mirror that holds the first one's files.
    for _ in range(2):
        _make_output_stale(api, project)
        run = _complete_run(api, project, backend_id)
        assert _read_output(api, project) == _RESULT
        assert "results/samples" in list_project_files(api, project, "results")
        assert _OUTPUT not in run["files_not_applied"], run


def _check_edit_survives(
    api: httpx.Client, project: dict[str, Any], backend_id: str
) -> None:
    _make_output_stale(api, project)
    # Sleeps for minutes once the output is written, and is cancelled there.
    run = submit_run(
        api, project, backend_id, "config/slow.yaml", snakemake_args=["--forceall"]
    )
    cancel = f"/api/v1/runs/{run['id']}/cancel"
    try:
        _wait_output_written(api, run["id"])
        edit = f"edited during run {run['id']}\n"
        # Not through the API, which refuses writes while a run is live: the
        # user edits a registered folder with their own tools.
        service_shell(
            "api",
            'printf %s "$2" > "$1"',
            f"{FIXTURE_CHECKOUT_PATH}/{_OUTPUT}",
            edit,
        )
        cancelled = api.post(cancel)
        assert cancelled.status_code == 200, cancelled.text
    except BaseException:
        with contextlib.suppress(httpx.HTTPError):
            api.post(cancel)
        raise
    assert poll_run(api, run["id"], until=TERMINAL, timeout=120.0) == "CANCELLED"

    delivered = wait_delivered(api, run["id"])
    assert _OUTPUT in delivered["files_not_applied"], delivered
    assert _read_output(api, project) == edit.encode()
