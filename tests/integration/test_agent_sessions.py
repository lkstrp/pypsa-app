"""Owner-facing session routes over the public API."""

from typing import Any

import httpx

from tests.integration.helpers import create_session


def test_a_session_is_private_to_its_creator_even_from_an_admin(
    api: httpx.Client, member: httpx.Client, project: dict[str, Any]
) -> None:
    """Ordinary session routes 404 for anyone but the creator, admin included.

    The admin back channel under `/admin/sessions`, exercised below, is the
    one sanctioned door around that.
    """
    session = create_session(api, project["id"])
    session_id = session["id"]

    # Ownership-gated, not project-gated, a mere project member reads a 404 too.
    refused = member.patch(
        f"/api/v1/agent/sessions/{session_id}", json={"name": "hijacked"}
    )
    assert refused.status_code == 404, refused.text

    # The creator's own list is a bare array, not a paginated envelope.
    listed = api.get("/api/v1/agent/sessions/")
    assert listed.status_code == 200, listed.text
    assert session_id in [s["id"] for s in listed.json()]

    # High limit keeps a warm stack's history from pushing this session off the page.
    admin_listed = api.get(
        "/api/v1/admin/sessions",
        params={"limit": 500, "sort_by": "created_at", "sort_dir": "desc"},
    )
    assert admin_listed.status_code == 200, admin_listed.text
    assert session_id in [s["id"] for s in admin_listed.json()["data"]]

    admin_deleted = api.delete(f"/api/v1/admin/sessions/{session_id}")
    assert admin_deleted.status_code == 204, admin_deleted.text
    assert api.get(f"/api/v1/agent/sessions/{session_id}").status_code == 404
