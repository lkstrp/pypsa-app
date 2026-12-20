"""Tests for the app-proxying console routes: projects and models."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp


async def test_projects_route_reflects_fake_data(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    project_id = await app.state.client.create_project("demo")

    response = await http_client.get("/api/projects")

    assert response.status_code == httpx.codes.OK
    rows = response.json()
    assert any(row["id"] == str(project_id) for row in rows)


async def test_models_route_reflects_fake_data(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = console_app
    fake.agent_state = "ready"
    fake.node_models = {"chat": "model-a"}
    fake.agent_models = ["model-a", "model-b"]

    response = await http_client.get("/api/models")

    assert response.status_code == httpx.codes.OK
    assert response.json() == {
        "agent": "ready",
        "node_models": {"chat": "model-a"},
        "agent_models": ["model-a", "model-b"],
    }


async def test_projects_route_502s_when_app_unreachable(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = console_app
    fake.unreachable = True

    response = await http_client.get("/api/projects")

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["detail"] == "app unreachable"
