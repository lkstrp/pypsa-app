"""The body limit groups match the routes: uploads are all in, and none is stale."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.routing import iter_route_contexts

from pypsa_app.backend.api.body_limit import GROUPS, UPLOADS
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import build_both_modes
from tests.support.asgi import answer_unread

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI


@pytest.fixture(scope="module")
def apps(tmp_path_factory: pytest.TempPathFactory) -> dict[str, FastAPI]:
    root: Path = tmp_path_factory.mktemp("apps")
    return build_both_modes(root)


def test_every_multipart_route_is_in_the_uploads_group(
    apps: dict[str, FastAPI],
) -> None:
    multipart = {
        (method.upper(), path)
        for app in apps.values()
        for path, operations in app.openapi()["paths"].items()
        for method, operation in operations.items()
        if "multipart/form-data" in operation.get("requestBody", {}).get("content", {})
    }

    assert multipart
    assert multipart <= UPLOADS.routes, (
        "add the route to `UPLOADS` in api/body_limit.py, "
        "so its body waits for a signed-in caller"
    )


def test_every_grouped_route_exists(apps: dict[str, FastAPI]) -> None:
    served = {
        (method, route.path)
        for app in apps.values()
        for route in iter_route_contexts(app.routes)
        for method in route.methods or ()
    }

    for group in GROUPS:
        assert group.routes <= served, "a grouped route was renamed or removed"


async def test_an_unmounted_group_answers_like_an_unrouted_path(
    apps: dict[str, FastAPI],
) -> None:
    store, unrouted = [
        await answer_unread(apps["local"], "PUT", f"{API_V1_PREFIX}/{path}", {})
        for path in ("store/pointers/x", "no-such-route")
    ]

    assert store.status == unrouted.status
    assert unrouted.status in (404, 405)
