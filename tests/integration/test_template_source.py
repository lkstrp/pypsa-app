"""A project of a registered model fills from the packed template, then runs.

The compose test overlay mounts a depth-1 checkout of the fixture commit as the
`fixture-workflow` template, so this drives publish, bind, fill and a real run
without any git host.
"""

from typing import Any
from uuid import uuid4

import httpx

from tests.integration.helpers import (
    RUN_TIMEOUT,
    TERMINAL,
    fixture_workflow_sha,
    list_project_files,
    poll_run,
    read_project_file,
    submit_run,
)


def test_project_fills_from_template_then_runs(
    api: httpx.Client, local_backend_id: str
) -> None:
    created = api.post(
        "/api/v1/projects/",
        json={"name": f"it-tpl-{uuid4().hex[:8]}", "model": "fixture-workflow"},
    )
    assert created.status_code == 201, created.text
    project: dict[str, Any] = created.json()
    try:
        status = api.get(f"/api/v1/projects/{project['id']}/workflow")
        assert status.status_code == 200, status.text
        assert status.json()["status"] == "unfilled", status.json()
        assert "Snakefile" not in list_project_files(api, project)

        # A read of a template path is the trigger that fills.
        content = read_project_file(api, project, "Snakefile")
        assert content.status_code == 200, content.text
        assert "rule" in content.text

        status = api.get(f"/api/v1/projects/{project['id']}/workflow")
        assert status.json()["status"] == "ready", status.json()

        run = submit_run(api, project, local_backend_id, "config/config.yaml")
        assert poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT) == (
            "COMPLETED"
        )

        body = api.get(f"/api/v1/runs/{run['id']}").json()
        # Dispatch commits the run folder on top of the template's commit.
        assert body["git_sha"], body
        assert body["git_sha"] != fixture_workflow_sha(), body
        pinned = api.get(f"/api/v1/projects/{project['id']}/workflow")
        assert pinned.status_code == 200, pinned.text
        assert pinned.json()["workflow_sha"] == fixture_workflow_sha(), pinned.text
    finally:
        api.delete(f"/api/v1/projects/{project['id']}")
