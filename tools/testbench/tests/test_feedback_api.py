"""POST /api/feedback: token, caps, rate limit."""

from __future__ import annotations

import asyncio
import base64
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import SecretStr

from testbench.feedback_routes import RateLimiter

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


async def test_untrusted_report_is_stored(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
    resp = await http.post("/api/feedback", json=_body(images=[_image()]))
    assert resp.status_code == 201
    row = app.state.feedback.get(resp.json()["id"])
    assert row is not None
    assert row.trusted is False
    assert row.comment == "it broke"
    path = app.state.feedback.image_path(row.id, 0)
    assert path is not None
    assert path.read_bytes() == PNG


async def test_matching_bearer_is_trusted(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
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


async def test_wrong_bearer_is_401(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
    app.state.config.receiver_token = SecretStr("s3cret")
    resp = await http.post(
        "/api/feedback", json=_body(), headers={"Authorization": "Bearer nope"}
    )
    assert resp.status_code == 401
    assert app.state.feedback.list() == []


async def test_bearer_with_unset_token_is_401(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
    assert app.state.config.receiver_token is None
    resp = await http.post(
        "/api/feedback", json=_body(), headers={"Authorization": "Bearer anything"}
    )
    assert resp.status_code == 401


async def test_fourth_image_is_422(testbench_app: Harness) -> None:
    _, http, _ = testbench_app
    resp = await http.post("/api/feedback", json=_body(images=[_image()] * 4))
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        _body(comment=""),
        _body(context={**_body()["context"], "user_hash": "xyz"}),
    ],
)
async def test_shape_errors_are_422(
    testbench_app: Harness, body: dict[str, Any]
) -> None:
    _, http, _ = testbench_app
    resp = await http.post("/api/feedback", json=body)
    assert resp.status_code == 422
    assert resp.json()["detail"]


async def test_non_json_content_type_is_422(testbench_app: Harness) -> None:
    _, http, _ = testbench_app
    resp = await http.post(
        "/api/feedback", content=b"{}", headers={"Content-Type": "text/plain"}
    )
    assert resp.status_code == 422


async def test_bad_base64_and_bad_magic_are_422(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
    bad = {"name": "s", "media_type": "image/png", "data": "!!not base64!!"}
    assert (
        await http.post("/api/feedback", json=_body(images=[bad]))
    ).status_code == 422
    jpg_as_png = _image(JPG, "image/png")
    assert (
        await http.post("/api/feedback", json=_body(images=[jpg_as_png]))
    ).status_code == 422
    assert app.state.feedback.list() == []


async def test_image_over_2mb_is_413(testbench_app: Harness, tmp_path: Path) -> None:
    app, http, _ = testbench_app
    big = PNG + b"0" * (2 * MB)
    resp = await http.post("/api/feedback", json=_body(images=[_image(big)]))
    assert resp.status_code == 413
    assert app.state.feedback.list() == []
    assert not (tmp_path / "feedback").exists()


async def test_body_over_8mb_is_413(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
    resp = await http.post("/api/feedback", json=_body(comment="x" * (9 * MB)))
    assert resp.status_code == 413
    assert app.state.feedback.list() == []


async def test_streamed_body_over_8mb_is_413(testbench_app: Harness) -> None:
    _, http, _ = testbench_app

    async def chunks() -> Any:
        for _ in range(9):
            yield b"x" * MB

    resp = await http.post(
        "/api/feedback", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 413


async def test_eleventh_report_is_429_until_window_passes(
    testbench_app: Harness,
) -> None:
    app, http, _ = testbench_app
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


async def test_rejected_reports_use_no_slot(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
    app.state.feedback_limiter = RateLimiter(1, 3600, Clock())
    assert (await http.post("/api/feedback", json=_body(comment=""))).status_code == 422
    assert (await http.post("/api/feedback", json=_body())).status_code == 201


async def test_parallel_reports_cannot_exceed_the_limit(testbench_app: Harness) -> None:
    app, http, _ = testbench_app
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
