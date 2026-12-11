"""A local-mode hub with no bucket, round-tripping through the fixture cluster.

Runs against `STACK=slurm-local` (`compose/compose.slurm-local.yaml`): the hub holds
its objects in the disk tier and the SSH courier pushes the objects the cluster
lacks, then pulls the proposal's objects back.
"""

import json
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    complete_run,
    ensure_workflow,
    service_shell,
    wait_published,
)
from tests.support.waiting import wait_for

# `slurm_local_backend_id` is a conftest fixture, resolved by its parameter name.

pytestmark = pytest.mark.slurm_local

# The cluster's tier under remote_root (compose/backends.slurm.yaml).
_CLUSTER_OBJECTS = "/scratch/pypsa-app/.cache/objects"


def _cluster_objects() -> dict[str, tuple[str, str]]:
    """Each cluster-tier object's name (hash) with its inode and mtime."""
    out = service_shell(
        "slurm",
        'find "$1" -type f -printf "%f %i %T@\\n" 2>/dev/null',
        _CLUSTER_OBJECTS,
    )
    return {
        name: (inode, mtime)
        for name, inode, mtime in (line.split() for line in out.splitlines())
    }


def _proposal_hashes(run_id: str) -> set[str]:
    """The blob hashes of a run's proposal, from its `delivered.json` on the cluster.

    The control dir is `<remote_root>/<workdir name>-<hash>/.pypsa-app/runs/<run id>`
    and `mark_delivered` writes the proposal document there, its new objects under
    `blobs`, each with a `hash`. A proposal retried after a failed first delivery
    marks the run published before it writes the file, so poll for it.
    """

    def parsed() -> set[str] | None:
        text = service_shell(
            "slurm",
            'cat /scratch/pypsa-app/*/.pypsa-app/runs/"$1"/delivered.json 2>/dev/null'
            " || true",
            run_id,
        )
        try:
            return {blob["hash"] for blob in json.loads(text)["blobs"]}
        except (json.JSONDecodeError, KeyError):
            return None

    return wait_for(
        parsed,
        timeout=60.0,
        interval=2.0,
        message=f"run {run_id} left no readable delivered.json on the cluster",
    )


def test_local_hub_round_trip_and_unchanged_rerun_pushes_nothing(
    api: httpx.Client, project: dict[str, Any], slurm_local_backend_id: str
) -> None:
    """A run publishes, lists and opens its outputs, and a second run pushes nothing."""
    ensure_workflow(api, project)
    first = complete_run(api, project, slurm_local_backend_id, "config/config.yaml")
    wait_published(api, first["id"])

    listing = api.get(
        f"/api/v1/projects/{project['id']}/workdir", params={"path": "results"}
    )
    assert listing.status_code == 200, listing.text
    paths = [entry["path"] for entry in listing.json()["entries"]]
    assert "results/output.txt" in paths, paths
    assert "results/samples" in paths, paths

    opened = api.get(f"/api/v1/projects/{project['id']}/workdir/results/output.txt")
    assert opened.status_code == 200, opened.text
    assert opened.content == b"fixture workflow ok\n", opened.content

    # The first run's stage filled the cluster tier from the hub.
    before = _cluster_objects()
    assert before, "the first run pushed nothing into the cluster tier"

    # The project is unchanged, so the second run's stage finds every object on
    # the cluster and the hub pushes none. The run's own propose still writes the
    # objects it snapshots (a fresh `.snakemake/log` file, say), so the tier may
    # grow, but only by that run's proposal blobs.
    second = complete_run(api, project, slurm_local_backend_id, "config/config.yaml")
    after = _cluster_objects()
    # An object the rerun did not need to push keeps its inode and mtime.
    assert {name: after.get(name) for name in before} == before
    assert after.keys() - before.keys() <= _proposal_hashes(str(second["id"]))
