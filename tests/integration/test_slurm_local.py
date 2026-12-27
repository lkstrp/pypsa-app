"""A local-mode hub with no bucket, round-tripping through the fixture cluster.

Runs against `STACK=slurm-local` (`compose/compose.slurm-local.yaml`): the hub holds
its objects in the disk tier and the SSH courier pushes the objects the cluster
lacks, then pulls the proposal's objects back.
"""

import hashlib
import json
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    RUN_TIMEOUT,
    TERMINAL,
    list_project_files,
    poll_run,
    read_project_file,
    register_fixture_checkout,
    service_shell,
    submit_run,
    wait_published,
)

# `slurm_local_backend_id` is a conftest fixture, resolved by its parameter name.

pytestmark = pytest.mark.slurm_local

# The cluster's tier under remote_root (compose/backends.slurm.yaml).
_CLUSTER_OBJECTS = "/scratch/pypsa-app/.cache/objects"


def _cluster_objects() -> set[str]:
    """The object names (hashes) in the cluster tier, read over the slurm shell."""
    return {
        path.rsplit("/", 1)[-1]
        for path in service_shell(
            "slurm", 'find "$1" -type f 2>/dev/null', _CLUSTER_OBJECTS
        ).split()
    }


def _proposal_hashes(run_id: str) -> set[str]:
    """The blob hashes of a run's proposal, from its `delivered.json` on the cluster.

    The control dir is `<remote_root>/<workdir name>-<hash>/.pypsa-app/runs/<run id>`
    and `mark_delivered` writes the proposal document there, its new objects under
    `blobs`, each with a `hash`.
    """
    text = service_shell(
        "slurm",
        'cat /scratch/pypsa-app/*/.pypsa-app/runs/"$1"/delivered.json',
        run_id,
    )
    return {blob["hash"] for blob in json.loads(text)["blobs"]}


def _file_hashes(api: httpx.Client, project: dict[str, Any], folder: str) -> set[str]:
    """The content hashes of a project folder's files."""
    hashes = set()
    for path in list_project_files(api, project, folder):
        opened = read_project_file(api, project, path, as_="download")
        assert opened.status_code == 200, opened.text
        hashes.add(hashlib.sha256(opened.content).hexdigest())
    return hashes


def _complete_run(
    api: httpx.Client, project: dict[str, Any], backend_id: str
) -> dict[str, Any]:
    """Submit a run, wait for COMPLETED and for its pull to land, return the run."""
    run = submit_run(api, project, backend_id, "config/config.yaml")
    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    if status != "COMPLETED":
        got = api.get(f"/api/v1/runs/{run['id']}").json()
        log = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
        pytest.fail(f"{status}: {got.get('status_reason')}\n{log.text[-3000:]}")
    return wait_published(api, run["id"])


def test_local_hub_round_trip_and_unchanged_rerun_pushes_only_its_run_folder(
    api: httpx.Client, slurm_local_backend_id: str
) -> None:
    """A run's outputs publish, list and open, a second run pushes its folder alone."""
    project = register_fixture_checkout(api)
    try:
        _check_round_trip(api, project, slurm_local_backend_id)
    finally:
        api.delete(f"/api/v1/projects/{project['id']}")


def _check_round_trip(
    api: httpx.Client, project: dict[str, Any], slurm_local_backend_id: str
) -> None:
    _complete_run(api, project, slurm_local_backend_id)

    paths = list_project_files(api, project, "results")
    assert "results/output.txt" in paths, paths
    assert "results/samples" in paths, paths

    opened = read_project_file(api, project, "results/output.txt", as_="download")
    assert opened.status_code == 200, opened.text
    assert opened.content == b"fixture workflow ok\n", opened.content

    # The first run's stage filled the cluster tier from the hub.
    before = _cluster_objects()
    assert before, "the first run pushed nothing into the cluster tier"

    # The project is unchanged, so the second run's stage finds every object on
    # the cluster but the files of the run's own folder, which the hub pushes. The
    # run's own propose still writes the objects it snapshots (a fresh
    # `.snakemake/log` file, say), so the tier may grow by that run's proposal
    # blobs too, and by nothing else.
    second = _complete_run(api, project, slurm_local_backend_id)
    after = _cluster_objects()
    assert before <= after
    run_folder = _file_hashes(api, project, f"runs/{second['id']}")
    assert after - before <= _proposal_hashes(str(second["id"])) | run_folder
