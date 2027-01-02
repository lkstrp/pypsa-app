"""Every route's rate limit tier is written down here, so a new route picks one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import iter_route_contexts

from pypsa_app.backend.api.ratelimit import (
    rate_limit_default,
    rate_limit_expensive,
    rate_limit_feedback,
    rate_limit_login,
    rate_limit_store,
)
from pypsa_app.backend.api.routes.project_files import limit_zip
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import build_both_modes

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi.dependencies.models import Dependant  # codespell:ignore

Route = tuple[str, str]

TIERS = (
    "none",
    "default",
    "store",
    "login",
    "expensive",
    "partly expensive",
    "store, partly expensive",
    "feedback",
)
# Health and the frontend sit outside the routers that carry a tier.
UNLIMITED: set[Route] = {
    ("GET", "/"),
    ("GET", "/health"),
    ("GET", "/{full_path:path}"),
}

_MARKERS = {
    rate_limit_login: "login",
    rate_limit_expensive: "expensive",
    rate_limit_feedback: "feedback",
    limit_zip: "partly expensive",
}

TABLE: dict[Route, str] = {
    ("GET", "/"): "none",
    ("GET", "/api/v1/admin/backends"): "default",
    ("GET", "/api/v1/admin/backends/{backend_id}"): "default",
    ("PUT", "/api/v1/admin/backends/{backend_id}/allowlist"): "default",
    ("DELETE", "/api/v1/admin/cache/redis"): "default",
    ("GET", "/api/v1/admin/cache/redis/stats"): "default",
    ("GET", "/api/v1/admin/projects"): "default",
    ("GET", "/api/v1/admin/runs"): "default",
    ("DELETE", "/api/v1/admin/runs/{run_id}"): "default",
    ("GET", "/api/v1/admin/sessions"): "default",
    ("DELETE", "/api/v1/admin/sessions/{session_id}"): "default",
    ("GET", "/api/v1/admin/usage"): "default",
    ("GET", "/api/v1/admin/users"): "default",
    ("POST", "/api/v1/admin/users"): "default",
    ("DELETE", "/api/v1/admin/users/{user_id}"): "default",
    ("GET", "/api/v1/admin/users/{user_id}"): "default",
    ("POST", "/api/v1/admin/users/{user_id}/approve"): "default",
    ("POST", "/api/v1/admin/users/{user_id}/disable"): "default",
    ("POST", "/api/v1/admin/users/{user_id}/enable"): "default",
    ("POST", "/api/v1/admin/users/{user_id}/reset-password"): "default",
    ("PATCH", "/api/v1/admin/users/{user_id}/role"): "default",
    ("GET", "/api/v1/admin/users/{user_id}/wallet"): "default",
    ("PATCH", "/api/v1/admin/users/{user_id}/wallet"): "default",
    ("POST", "/api/v1/admin/users/{user_id}/wallet/grants"): "default",
    ("GET", "/api/v1/agent/graph"): "default",
    ("GET", "/api/v1/agent/sessions/"): "default",
    ("POST", "/api/v1/agent/sessions/"): "default",
    ("DELETE", "/api/v1/agent/sessions/{session_id}"): "default",
    ("GET", "/api/v1/agent/sessions/{session_id}"): "default",
    ("PATCH", "/api/v1/agent/sessions/{session_id}"): "default",
    ("POST", "/api/v1/agent/sessions/{session_id}/cancel"): "default",
    ("POST", "/api/v1/agent/sessions/{session_id}/fork"): "expensive",
    ("POST", "/api/v1/agent/sessions/{session_id}/messages"): "default",
    (
        "PUT",
        "/api/v1/agent/sessions/{session_id}/messages/{message_id}/active-version",
    ): "default",
    (
        "POST",
        "/api/v1/agent/sessions/{session_id}/messages/{message_id}/regenerate",
    ): "default",
    (
        "POST",
        "/api/v1/agent/sessions/{session_id}/messages/{message_id}/undo",
    ): "default",
    ("GET", "/api/v1/agent/sessions/{session_id}/stream"): "default",
    ("GET", "/api/v1/agent/sessions/{session_id}/study"): "default",
    ("POST", "/api/v1/auth/forgot-password"): "login",
    ("POST", "/api/v1/auth/login"): "login",
    ("POST", "/api/v1/auth/logout"): "default",
    ("GET", "/api/v1/auth/me"): "default",
    ("PUT", "/api/v1/auth/password"): "default",
    ("POST", "/api/v1/auth/register"): "login",
    ("POST", "/api/v1/auth/reset-password"): "login",
    ("POST", "/api/v1/auth/setup"): "login",
    ("POST", "/api/v1/auth/verify"): "login",
    ("POST", "/api/v1/charts/render"): "expensive",
    ("POST", "/api/v1/feedback"): "feedback",
    ("GET", "/api/v1/me/usage"): "default",
    ("GET", "/api/v1/me/wallet"): "default",
    ("GET", "/api/v1/models/"): "default",
    ("GET", "/api/v1/models/{model_id}"): "default",
    ("GET", "/api/v1/projects/"): "default",
    ("POST", "/api/v1/projects/"): "default",
    ("GET", "/api/v1/projects/browse"): "default",
    ("POST", "/api/v1/projects/open-file"): "default",
    ("POST", "/api/v1/projects/register"): "default",
    ("DELETE", "/api/v1/projects/{project_id}"): "default",
    ("GET", "/api/v1/projects/{project_id}"): "default",
    ("PATCH", "/api/v1/projects/{project_id}"): "default",
    ("GET", "/api/v1/projects/{project_id}/boards/{scope_kind}"): "default",
    ("POST", "/api/v1/projects/{project_id}/boards/{scope_kind}/entries"): "expensive",
    (
        "DELETE",
        "/api/v1/projects/{project_id}/boards/{scope_kind}/entries/{entry_id}",
    ): "default",
    ("PUT", "/api/v1/projects/{project_id}/boards/{scope_kind}/order"): "default",
    ("POST", "/api/v1/projects/{project_id}/boards/{scope_kind}/restore"): "default",
    ("GET", "/api/v1/projects/{project_id}/charts/by-address"): "default",
    ("GET", "/api/v1/projects/{project_id}/contents"): "default",
    ("GET", "/api/v1/projects/{project_id}/documents"): "default",
    ("POST", "/api/v1/projects/{project_id}/documents"): "default",
    ("DELETE", "/api/v1/projects/{project_id}/documents/{document_id}"): "default",
    ("GET", "/api/v1/projects/{project_id}/documents/{document_id}"): "default",
    (
        "PUT",
        "/api/v1/projects/{project_id}/documents/{document_id}",
    ): "partly expensive",
    (
        "POST",
        "/api/v1/projects/{project_id}/documents/{document_id}/duplicate",
    ): "default",
    ("POST", "/api/v1/projects/{project_id}/documents/{document_id}/keep"): "default",
    (
        "GET",
        "/api/v1/projects/{project_id}/documents/{document_id}/versions",
    ): "default",
    (
        "POST",
        "/api/v1/projects/{project_id}/documents/{document_id}/versions/{number}/restore",
    ): "default",
    ("GET", "/api/v1/projects/{project_id}/files"): "default",
    ("GET", "/api/v1/projects/{project_id}/files/{path:path}"): "partly expensive",
    ("GET", "/api/v1/projects/{project_id}/history/bundle"): "expensive",
    ("POST", "/api/v1/projects/{project_id}/map-layers/render"): "expensive",
    ("GET", "/api/v1/projects/{project_id}/map-sources"): "default",
    ("GET", "/api/v1/projects/{project_id}/members"): "default",
    ("POST", "/api/v1/projects/{project_id}/members"): "default",
    ("GET", "/api/v1/projects/{project_id}/members/lookup"): "default",
    ("DELETE", "/api/v1/projects/{project_id}/members/{user_id}"): "default",
    ("PATCH", "/api/v1/projects/{project_id}/members/{user_id}"): "default",
    ("DELETE", "/api/v1/projects/{project_id}/networks"): "default",
    ("GET", "/api/v1/projects/{project_id}/networks"): "default",
    ("GET", "/api/v1/projects/{project_id}/networks/catalogue"): "expensive",
    (
        "GET",
        "/api/v1/projects/{project_id}/networks/components/{component_name}",
    ): "default",
    ("GET", "/api/v1/projects/{project_id}/networks/detail"): "default",
    ("GET", "/api/v1/projects/{project_id}/networks/export"): "expensive",
    ("GET", "/api/v1/projects/{project_id}/networks/map"): "expensive",
    ("GET", "/api/v1/projects/{project_id}/networks/map/snapshots"): "default",
    ("GET", "/api/v1/projects/{project_id}/networks/map/sources"): "expensive",
    ("GET", "/api/v1/projects/{project_id}/networks/map/values"): "expensive",
    ("POST", "/api/v1/projects/{project_id}/networks/upload"): "default",
    ("GET", "/api/v1/projects/{project_id}/run-file"): "default",
    ("GET", "/api/v1/projects/{project_id}/uses"): "default",
    ("POST", "/api/v1/projects/{project_id}/workdir/files"): "default",
    ("GET", "/api/v1/projects/{project_id}/workflow"): "default",
    ("GET", "/api/v1/runs/"): "default",
    ("POST", "/api/v1/runs/"): "default",
    ("GET", "/api/v1/runs/backends"): "default",
    ("DELETE", "/api/v1/runs/{run_id}"): "default",
    ("GET", "/api/v1/runs/{run_id}"): "default",
    ("POST", "/api/v1/runs/{run_id}/cancel"): "default",
    ("GET", "/api/v1/runs/{run_id}/config"): "default",
    ("GET", "/api/v1/runs/{run_id}/config/deviations"): "default",
    ("GET", "/api/v1/runs/{run_id}/inputs"): "default",
    ("GET", "/api/v1/runs/{run_id}/jobs"): "default",
    ("GET", "/api/v1/runs/{run_id}/logs"): "default",
    ("GET", "/api/v1/settings/agent-llm"): "default",
    ("PUT", "/api/v1/settings/agent-llm"): "default",
    ("POST", "/api/v1/settings/agent-llm/test"): "default",
    ("GET", "/api/v1/settings/agent-models"): "default",
    ("PATCH", "/api/v1/settings/agent-models"): "default",
    ("POST", "/api/v1/settings/agent-models/refresh"): "default",
    ("GET", "/api/v1/settings/instance"): "default",
    ("DELETE", "/api/v1/settings/instance/{name}"): "default",
    ("PUT", "/api/v1/settings/instance/{name}"): "default",
    ("GET", "/api/v1/store/objects/{digest}"): "store",
    ("GET", "/api/v1/store/pointers/{name}"): "store",
    ("PUT", "/api/v1/store/pointers/{name}"): "store, partly expensive",
    (
        "POST",
        "/api/v1/store/projects/{project_id}/snapshots",
    ): "store, partly expensive",
    ("GET", "/api/v1/store/projects/{project_id}/snapshots/current"): "store",
    ("GET", "/api/v1/store/projects/{project_id}/snapshots/{version}"): "store",
    ("POST", "/api/v1/store/uploads"): "store",
    ("POST", "/api/v1/store/uploads/complete"): "store, partly expensive",
    ("POST", "/api/v1/store/uploads/parts"): "store, partly expensive",
    ("POST", "/api/v1/tables/render"): "expensive",
    ("GET", "/api/v1/version/"): "default",
    ("GET", "/health"): "none",
    ("GET", "/{full_path:path}"): "none",
}


def _calls(node: Dependant) -> Iterator[object]:  # codespell:ignore
    for sub in node.dependencies:
        yield sub.call
        yield from _calls(sub)


def found_tiers(app: FastAPI) -> dict[Route, str]:
    """The tier of every route of `app`, as its code has it."""
    found: dict[Route, str] = {}
    for context in iter_route_contexts(app.routes):
        tree = getattr(context, "dependant", None)  # codespell:ignore
        if tree is None:  # the docs pages and /assets
            continue
        calls = set(_calls(tree))
        tiers = {tier for call, tier in _MARKERS.items() if call in calls}
        if "enforce_expensive" in context.endpoint.__code__.co_names:
            tiers.add("partly expensive")
        tier = " and ".join(sorted(tiers))
        if rate_limit_default in calls:
            tier = tier or "default"
        elif rate_limit_store in calls:
            tier = f"store, {tier}" if tier else "store"
        else:
            tier = f"{tier} without default" if tier else "none"
        for method in context.methods:
            found[method, context.path] = tier
    return found


def mismatches(found: dict[Route, str], table: dict[Route, str]) -> list[str]:
    """One line for each route the code and the table disagree on."""
    return [
        f"{method} {path}: table says {table.get((method, path), 'nothing')}, "
        f"the route has {found.get((method, path), 'no route')}"
        for method, path in sorted(found.keys() | table.keys())
        if found.get((method, path)) != table.get((method, path))
    ]


def _failure(lines: list[str]) -> str:
    return "\n".join(
        [f"Add the route to TABLE with its tier, one of: {', '.join(TIERS)}.", *lines]
    )


@pytest.fixture
def found(tmp_path: Path) -> dict[Route, str]:
    """The tiers of both modes' apps, with every optional router mounted."""
    apps = build_both_modes(tmp_path)
    tiers = found_tiers(apps["server"])
    for route, tier in found_tiers(apps["local"]).items():
        if tiers.setdefault(route, tier) != tier:
            tiers[route] = f"{tiers[route]} in server mode, {tier} in local mode"
    return tiers


def test_every_route_has_the_tier_the_table_names(found):
    lines = mismatches(found, TABLE)
    assert not lines, _failure(lines)


def test_every_api_route_carries_the_default_or_store_tier(found):
    api = {
        route: tier
        for route, tier in found.items()
        if route[1].startswith(API_V1_PREFIX)
    }
    assert api
    assert not [
        route
        for route, tier in api.items()
        if tier.endswith(("none", "without default"))
    ]
    assert {route for route, tier in found.items() if tier == "none"} == UNLIMITED


def test_an_unlisted_route_is_reported():
    router = APIRouter(dependencies=[Depends(rate_limit_default)])

    @router.post("/unlisted")
    def unlisted() -> None:
        pass

    app = FastAPI()
    app.include_router(router)

    lines = mismatches(found_tiers(app), {})

    assert lines == ["POST /unlisted: table says nothing, the route has default"]
    assert "Add the route to TABLE" in _failure(lines)
