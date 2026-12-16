"""Tests for the console's static mount and its SPA deep-link fallback."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

import console.app as app_module
from console.app import create_app
from console.config import ConsoleConfig
from console.store.db import open_db
from console.store.spans import SpanStore

_INDEX_HTML = "<html><body>console</body></html>"


@pytest.fixture
async def static_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> httpx.AsyncClient:
    """A console app whose static dir holds a known index.html, over ASGITransport."""
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "index.html").write_text(_INDEX_HTML)
    monkeypatch.setattr(app_module, "_STATIC_DIR", static_dir)
    config = ConsoleConfig(data_dir=tmp_path / "data")
    app = create_app(config, store=SpanStore(open_db(Path(":memory:"))))
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_root_serves_index(static_client: httpx.AsyncClient) -> None:
    response = await static_client.get("/")
    assert response.status_code == 200
    assert response.text == _INDEX_HTML


async def test_deep_link_falls_back_to_index(static_client: httpx.AsyncClient) -> None:
    response = await static_client.get("/sessions/some-session-id")
    assert response.status_code == 200
    assert response.text == _INDEX_HTML


async def test_unknown_api_path_stays_404(static_client: httpx.AsyncClient) -> None:
    response = await static_client.get("/api/nope")
    assert response.status_code == 404
    assert response.text != _INDEX_HTML
