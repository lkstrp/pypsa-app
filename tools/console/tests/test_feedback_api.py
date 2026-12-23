"""POST /api/feedback: token, caps, rate limit."""

from __future__ import annotations

import asyncio
import base64
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import SecretStr

from console.ingest.feedback_routes import RateLimiter

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Harness = tuple[FastAPI, httpx.AsyncClient, FakeApp]

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
JPG = b"\xff\xd8\xff\xe0" + b"0" * 16
MB = 1024 * 1024


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "bug",
        "comment": "it broke",
        "context": {
            "service_name": "pypsa-app",
            "mode": "server",
            "app_version": "1.0",
            "route": "/x",
            "user_agent": "ua",
            "session_id": None,
            "user_hash": None,
        },
    }
    body.update(over)
    return body


def _image(data: bytes = PNG, media_type: str = "image/png") -> dict[str, str]:
    return {"name": "s", "media_type": media_type, "data": _b64(data)}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_untrusted_report_is_stored(console_app: Harness) -> None:
    app, http, _ = console_app
    resp = await http.post("/api/feedback", json=_body(images=[_image()]))
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    assert row.trusted is False
    assert row.comment == "it broke"
    path = app.state.feedback.image_path(row.id, 0)
    assert path is not None
    assert path.read_bytes() == PNG


ENVIRONMENT = {
    "viewport": {"width": 1280, "height": 800, "device_pixel_ratio": 2.0},
    "webgl": {"webgl2": True, "renderer": None},
    "theme": "dark",
    "project_id": "p1",
    "network_id": None,
    "map": {
        "center": [13.4, 52.5],
        "zoom": 5.5,
        "layers": [{"id": "buses", "type": "circle", "visible": True}],
    },
    "recent_routes": ["/a", "/b"],
}
WARNING = {"at": "2026-02-01T09:59:00Z", "kind": "warn", "message": "slow"}


async def test_richer_diagnostics_are_stored(console_app: Harness) -> None:
    _, http, _ = console_app
    diagnostics = {"environment": ENVIRONMENT, "client_warnings": [WARNING]}
    resp = await http.post("/api/feedback", json=_body(diagnostics=diagnostics))
    assert resp.status_code == 201
    detail = (await http.get(f"/api/inbox/{resp.json()['id']}")).json()
    assert detail["diagnostics"]["environment"] == ENVIRONMENT
    assert detail["diagnostics"]["client_warnings"] == [WARNING]


ASSISTANT = {
    "message_id": "6f0c1c2e-8a43-4f0e-9d53-0a1b2c3d4e5f",
    "tool_calls": [{"name": "run_query", "args": '{"q": 1}', "error": "boom"}],
}


async def test_origin_and_assistant_context_are_stored_and_shown(
    console_app: Harness,
) -> None:
    _, http, _ = console_app
    body = _body(origin="assistant", diagnostics={"assistant": ASSISTANT})
    resp = await http.post("/api/feedback", json=body)
    assert resp.status_code == 201
    new_id = resp.json()["id"]
    detail = (await http.get(f"/api/inbox/{new_id}")).json()
    assert detail["origin"] == "assistant"
    assert detail["diagnostics"]["assistant"] == ASSISTANT
    listed = (await http.get("/api/inbox")).json()
    assert [r["origin"] for r in listed] == ["assistant"]


async def test_a_report_without_origin_has_none(console_app: Harness) -> None:
    _, http, _ = console_app
    resp = await http.post("/api/feedback", json=_body())
    detail = (await http.get(f"/api/inbox/{resp.json()['id']}")).json()
    assert detail["origin"] is None
    assert detail["diagnostics"]["assistant"] is None


@pytest.mark.parametrize(
    "diagnostics",
    [{}, {"environment": None, "client_warnings": None}, {"client_warnings": []}],
)
async def test_richer_diagnostics_are_optional(
    console_app: Harness, diagnostics: dict[str, Any]
) -> None:
    _, http, _ = console_app
    resp = await http.post("/api/feedback", json=_body(diagnostics=diagnostics))
    assert resp.status_code == 201


async def test_trusted_report_keeps_its_reporter(console_app: Harness) -> None:
    app, http, _ = console_app
    app.state.config.receiver_token = SecretStr("s3cret")
    body = _body()
    body["context"]["reporter"] = "staff@example.org"
    resp = await http.post(
        "/api/feedback", json=body, headers={"Authorization": "Bearer s3cret"}
    )
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    assert row.reporter == "staff@example.org"


async def test_untrusted_report_drops_its_reporter(console_app: Harness) -> None:
    app, http, _ = console_app
    body = _body()
    body["context"]["reporter"] = "staff@example.org"
    resp = await http.post("/api/feedback", json=body)
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    assert row.reporter is None
    assert row.context.reporter is None


async def test_matching_bearer_is_trusted(console_app: Harness) -> None:
    app, http, _ = console_app
    app.state.config.receiver_token = SecretStr("s3cret")
    resp = await http.post(
        "/api/feedback",
        json=_body(images=[_image(JPG, "image/jpeg")]),
        headers={"Authorization": "Bearer s3cret"},
    )
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    assert row.trusted is True
    path = app.state.feedback.image_path(row.id, 0)
    assert path is not None
    assert path.suffix == ".jpg"


async def test_warnings_and_environment_are_stored(console_app: Harness) -> None:
    app, http, _ = console_app
    diagnostics = {
        "client_warnings": [{"at": "t", "kind": "warn", "message": "slow"}],
        "environment": {
            "viewport": {"width": 1280, "height": 800, "device_pixel_ratio": 2.0},
            "webgl": {"webgl2": True, "renderer": "ANGLE"},
            "theme": "dark",
            "project_id": "p1",
            "network_id": "n1.nc",
            "map": {
                "center": [13.4, 52.5],
                "zoom": 5.0,
                "layers": [{"id": "buses", "type": "circle", "visible": True}],
            },
            "recent_routes": ["/projects/p1"],
        },
    }
    resp = await http.post("/api/feedback", json=_body(diagnostics=diagnostics))
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    stored = row.diagnostics.model_dump(mode="json")
    assert stored["client_warnings"] == diagnostics["client_warnings"]
    assert stored["environment"] == diagnostics["environment"]


async def test_a_map_without_a_camera_is_stored(console_app: Harness) -> None:
    app, http, _ = console_app
    environment = {
        "viewport": {"width": 1280, "height": 800, "device_pixel_ratio": 2.0},
        "webgl": {"webgl2": True, "renderer": None},
        "theme": "light",
        "map": {"center": None, "zoom": None, "layers": []},
    }
    resp = await http.post(
        "/api/feedback", json=_body(diagnostics={"environment": environment})
    )
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    stored = row.diagnostics.model_dump(mode="json")["environment"]["map"]
    assert stored == {"center": None, "zoom": None, "layers": []}


async def test_wrong_bearer_is_401(console_app: Harness) -> None:
    app, http, _ = console_app
    app.state.config.receiver_token = SecretStr("s3cret")
    resp = await http.post(
        "/api/feedback", json=_body(), headers={"Authorization": "Bearer nope"}
    )
    assert resp.status_code == 401
    assert app.state.feedback.list() == []


@pytest.mark.parametrize("header", ["Bearer ", "Bearer"])
async def test_empty_bearer_never_matches_an_empty_token(
    console_app: Harness, header: str
) -> None:
    app, http, _ = console_app
    app.state.config.receiver_token = SecretStr("")
    resp = await http.post(
        "/api/feedback", json=_body(), headers={"Authorization": header}
    )
    assert resp.status_code == 401
    assert app.state.feedback.list() == []


async def test_bearer_with_unset_token_is_401(console_app: Harness) -> None:
    app, http, _ = console_app
    assert app.state.config.receiver_token is None
    resp = await http.post(
        "/api/feedback", json=_body(), headers={"Authorization": "Bearer anything"}
    )
    assert resp.status_code == 401


async def test_fourth_image_is_422(console_app: Harness) -> None:
    _, http, _ = console_app
    resp = await http.post("/api/feedback", json=_body(images=[_image()] * 4))
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        _body(comment=""),
        _body(context={**_body()["context"], "user_hash": "xyz"}),
        _body(diagnostics={"environment": {**ENVIRONMENT, "theme": "blue"}}),
        _body(diagnostics={"client_warnings": [WARNING] * 51}),
    ],
)
async def test_shape_errors_are_422(console_app: Harness, body: dict[str, Any]) -> None:
    _, http, _ = console_app
    resp = await http.post("/api/feedback", json=body)
    assert resp.status_code == 422
    assert resp.json()["detail"]


async def test_non_json_content_type_is_422(console_app: Harness) -> None:
    _, http, _ = console_app
    resp = await http.post(
        "/api/feedback", content=b"{}", headers={"Content-Type": "text/plain"}
    )
    assert resp.status_code == 422


async def test_bad_base64_and_bad_magic_are_422(console_app: Harness) -> None:
    app, http, _ = console_app
    bad = {"name": "s", "media_type": "image/png", "data": "!!not base64!!"}
    assert (
        await http.post("/api/feedback", json=_body(images=[bad]))
    ).status_code == 422
    jpg_as_png = _image(JPG, "image/png")
    assert (
        await http.post("/api/feedback", json=_body(images=[jpg_as_png]))
    ).status_code == 422
    assert app.state.feedback.list() == []


async def test_image_over_2mb_is_413(console_app: Harness, tmp_path: Path) -> None:
    app, http, _ = console_app
    big = PNG + b"0" * (2 * MB)
    resp = await http.post("/api/feedback", json=_body(images=[_image(big)]))
    assert resp.status_code == 413
    assert app.state.feedback.list() == []
    assert not (tmp_path / "feedback").exists()


async def test_body_over_8mb_is_413(console_app: Harness) -> None:
    app, http, _ = console_app
    resp = await http.post("/api/feedback", json=_body(comment="x" * (9 * MB)))
    assert resp.status_code == 413
    assert app.state.feedback.list() == []


async def test_streamed_body_over_8mb_is_413(console_app: Harness) -> None:
    _, http, _ = console_app

    async def chunks() -> Any:
        for _ in range(9):
            yield b"x" * MB

    resp = await http.post(
        "/api/feedback", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 413


async def test_eleventh_report_is_429_until_window_passes(
    console_app: Harness,
) -> None:
    app, http, _ = console_app
    clock = Clock()
    app.state.feedback_limiter = RateLimiter(10, 3600, clock)
    for _ in range(10):
        assert (await http.post("/api/feedback", json=_body())).status_code == 201
        clock.now += 1
    resp = await http.post("/api/feedback", json=_body())
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == str(3600 - 10)
    clock.now = 1000.0 + 3600
    assert (await http.post("/api/feedback", json=_body())).status_code == 201


async def test_rejected_reports_use_no_slot(console_app: Harness) -> None:
    app, http, _ = console_app
    app.state.feedback_limiter = RateLimiter(1, 3600, Clock())
    assert (await http.post("/api/feedback", json=_body(comment=""))).status_code == 422
    assert (await http.post("/api/feedback", json=_body())).status_code == 201


async def test_trusted_reports_skip_the_rate_limit(console_app: Harness) -> None:
    app, http, _ = console_app
    app.state.config.receiver_token = SecretStr("s3cret")
    app.state.feedback_limiter = RateLimiter(1, 3600, Clock())
    auth = {"Authorization": "Bearer s3cret"}
    for _ in range(3):
        resp = await http.post("/api/feedback", json=_body(), headers=auth)
        assert resp.status_code == 201
    assert (await http.post("/api/feedback", json=_body())).status_code == 201
    assert (await http.post("/api/feedback", json=_body())).status_code == 429


async def test_parallel_reports_cannot_exceed_the_limit(console_app: Harness) -> None:
    app, http, _ = console_app
    app.state.feedback_limiter = RateLimiter(3, 3600, Clock())
    resps = await asyncio.gather(
        *(http.post("/api/feedback", json=_body()) for _ in range(8))
    )
    codes = sorted(r.status_code for r in resps)
    assert codes == [201] * 3 + [429] * 5
    assert len(app.state.feedback.list()) == 3


def test_expired_ip_keys_are_evicted() -> None:
    clock = Clock()
    limiter = RateLimiter(10, 3600, clock)
    limiter.record("1.1.1.1")
    limiter.record("2.2.2.2")
    clock.now += 3601
    limiter.record("3.3.3.3")
    assert list(limiter._hits) == ["3.3.3.3"]
