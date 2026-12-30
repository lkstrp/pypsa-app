"""Local mode answers an API request only with the start's token."""

import asyncio
import hashlib
import logging
import os
import stat
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from pypsa_app.backend import local_instance
from pypsa_app.backend.api.local_token import LocalTokenMiddleware
from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import LOCAL_BASE_URL, POSTGRES_URL, REDIS_URL
from tests.support.link_page import link_in
from tests.support.settings import settings_override

PORT = 8123
COOKIE = f"pypsa_app_local_{PORT}"
OPENAPI = f"{API_V1_PREFIX}/openapi.json"
REFUSAL = {
    "detail": "Open the link that pypsa-app printed in the terminal.",
    "code": "local_token_required",
}


def _local(data_dir: Path, **kwargs: object) -> FastAPI:
    settings = settings_override(
        mode="local", app={"data_dir": str(data_dir), "port": PORT}
    )
    return create_app(settings, serve_file_host=False, **kwargs)


@pytest.fixture
def token(tmp_path: Path) -> str:
    return local_instance.write_token(tmp_path)


@pytest.fixture
def app(tmp_path: Path, token: str) -> FastAPI:
    return _local(tmp_path)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url=LOCAL_BASE_URL, follow_redirects=False)


def _bearer(value: str) -> dict[str, str]:
    return {"authorization": f"Bearer {value}"}


def _cookie(value: str, name: str = COOKIE) -> dict[str, str]:
    return {"cookie": f"other=1; {name}={value}"}


@pytest.mark.parametrize(
    "headers",
    [
        lambda _t: {},
        lambda _t: _bearer("wrong"),
        lambda _t: _bearer(""),
        lambda t: {"authorization": f"Basic {t}"},
        lambda t: _cookie(t, "pypsa_app_local_8124"),
        lambda _t: _cookie("wrong"),
        lambda _t: {"authorization": "Bearer \xff"},
    ],
    ids=[
        "none",
        "wrong-bearer",
        "empty-bearer",
        "other-scheme",
        "other-port-cookie",
        "wrong-cookie",
        "non-ascii",
    ],
)
def test_api_is_refused_without_the_token(client, token, headers) -> None:
    sent = {k: v.encode("latin-1") for k, v in headers(token).items()}
    response = client.get(OPENAPI, headers=sent)
    assert response.status_code == 401
    assert response.json() == REFUSAL


@pytest.mark.parametrize("headers", [_bearer, _cookie], ids=["bearer", "cookie"])
def test_api_accepts_the_token(client, token, headers) -> None:
    assert client.get(OPENAPI, headers=headers(token)).status_code == 200


def test_the_query_token_does_not_open_the_api(client, token) -> None:
    assert client.get(f"{OPENAPI}?token={token}").status_code == 401


@pytest.mark.parametrize("headers", [_bearer, _cookie], ids=["bearer", "cookie"])
def test_event_streams_and_downloads(tmp_path: Path, headers) -> None:
    file = tmp_path / "a.csv"
    file.write_text("a,b\n")
    inner = FastAPI()

    @inner.get("/api/events")
    def events() -> StreamingResponse:
        return StreamingResponse(iter(["data: 1\n\n"]), media_type="text/event-stream")

    @inner.get("/api/download")
    def download() -> FileResponse:
        return FileResponse(file, filename="a.csv")

    client = TestClient(
        LocalTokenMiddleware(inner, token="t" * 43, data_dir=tmp_path, port=PORT)
    )
    for path, body in (("/api/events", "data: 1\n\n"), ("/api/download", "a,b\n")):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=headers("t" * 43)).text == body


def test_websockets_below_api_need_the_token(tmp_path: Path) -> None:
    inner = FastAPI()

    @inner.websocket("/api/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text("hi")

    client = TestClient(
        LocalTokenMiddleware(inner, token="t" * 43, data_dir=tmp_path, port=PORT)
    )
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/ws"):
        pass
    with client.websocket_connect("/api/ws", headers=_bearer("t" * 43)) as socket:
        assert socket.receive_text() == "hi"


def test_every_api_route_is_guarded_and_nothing_else_is_an_api(app, client) -> None:
    open_paths = {
        "/",
        "/health",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/assets",
        "/{full_path:path}",
    }
    routes = list(iter_route_contexts(app.routes))
    guarded = [r for r in routes if r.path.startswith(f"{API_V1_PREFIX}/")]
    assert len(guarded) > 50
    assert {r.path for r in routes if r not in guarded} <= open_paths
    for route in guarded:
        path = route.path.replace("{", "").replace("}", "")
        for method in (route.methods or set()) | {"HEAD", "OPTIONS"}:
            assert client.request(method, path).status_code == 401, (method, path)


@pytest.mark.parametrize(
    "path",
    [
        "/%61pi/v1/openapi.json",
        "/api%2Fv1%2Fopenapi.json",
        "/api/v1//openapi.json",
        "/api//v1/openapi.json",
        "/api/../api/v1/openapi.json",
        "//api/v1/openapi.json",
        "/API/v1/openapi.json",
        "/api",
    ],
)
def test_path_variants_never_reach_the_api(client, path: str) -> None:
    response = client.get(f"http://localhost{path}")
    assert response.status_code == 401 or "openapi" not in response.text


def test_a_root_path_does_not_hide_the_api(app) -> None:
    client = TestClient(app, base_url=LOCAL_BASE_URL, root_path="/prefix")
    assert client.get(f"/prefix{OPENAPI}").status_code == 401


def test_health_and_the_static_app_stay_open(client) -> None:
    assert client.get("/health").status_code != 401
    assert client.get("/docs").status_code == 200
    assert client.get("/projects/x").status_code != 401


def test_the_host_check_answers_first(client, token) -> None:
    response = client.get(
        f"/?token={token}", headers={"host": "evil.example", **_bearer(token)}
    )
    assert response.status_code == 400
    assert "set-cookie" not in response.headers


def test_the_swap_sets_the_cookie_and_keeps_other_parameters(client, token) -> None:
    response = client.get(f"/projects/a%2Fb?x=1%202&token={token}&y=a+b&x=&flag")
    assert response.status_code == 303
    assert response.headers["location"] == "/projects/a%2Fb?x=1%202&y=a+b&x=&flag"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}={token};")
    for flag in ("HttpOnly", "SameSite=strict", "Path=/"):
        assert flag in cookie
    client.cookies.clear()
    assert client.get(OPENAPI, headers=_cookie(token)).status_code == 200


def test_an_encoded_parameter_name_is_swapped_too(client, token) -> None:
    response = client.get(f"/?%74oken={token}")
    assert response.headers["location"] == "/"
    assert COOKIE in response.headers["set-cookie"]


@pytest.mark.parametrize("value", ["wrong", "", "%2E%2E%2Ftoken", "../token", "%FF"])
def test_an_invalid_value_redirects_without_a_cookie(client, value: str) -> None:
    response = client.get(f"/?a=1&token={value}")
    assert response.status_code == 303
    assert response.headers["location"] == "/?a=1"
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "target",
    [
        "//evil.example/x",
        "///evil.example",
        "/\\evil.example",
        "\\\\evil.example",
        "/%2F%2Fevil.example",
        "/\t/evil.example",
        "/\r\nSet-Cookie:a=b",
        "http://evil.example/",
    ],
)
def test_the_redirect_never_leaves_the_app(tmp_path: Path, target: str) -> None:
    """Fed as a raw scope, since a test client normalizes such targets."""
    middleware = LocalTokenMiddleware(
        FastAPI(), token="t" * 43, data_dir=tmp_path, port=PORT
    )
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": target,
        "raw_path": target.encode(),
        "query_string": b"token=x",
        "headers": [],
    }
    asyncio.run(middleware(scope, None, send))
    location = dict(sent[0]["headers"])[b"location"].decode("ascii")
    assert sent[0]["status"] == 303
    assert location.startswith("/")
    assert not location.startswith("//")
    assert not any(c == "\\" or ord(c) <= 32 for c in location)


def test_a_link_code_works_once(client, tmp_path: Path, token: str) -> None:
    code = local_instance.mint_link_code(tmp_path)
    first = client.get(f"/?token={code}")
    assert f"{COOKIE}={token}" in first.headers["set-cookie"]
    client.cookies.clear()
    assert "set-cookie" not in client.get(f"/?token={code}").headers


def test_the_link_page_is_private_and_holds_a_code(tmp_path: Path) -> None:
    url = local_instance.write_link_page(tmp_path, "http://h:1/", "/p?a=1")

    [page] = (tmp_path / "link-codes").glob("*.html")
    assert url == page.resolve().as_uri()
    assert _mode(page) == 0o600
    link, code = link_in(url).split("&token=")
    assert link == "http://h:1/p?a=1"
    assert local_instance.redeem_link_code(tmp_path, code)
    local_instance.write_token(tmp_path)
    assert not page.exists()


def test_a_link_code_expires(tmp_path: Path) -> None:
    fresh, old = (local_instance.mint_link_code(tmp_path) for _ in range(2))
    name = hashlib.sha256(old.encode()).hexdigest()
    then = time.time() - 301
    os.utime(tmp_path / "link-codes" / name, (then, then))
    assert not local_instance.redeem_link_code(tmp_path, old)
    assert local_instance.redeem_link_code(tmp_path, fresh)


@pytest.mark.parametrize("code", ["", "..", "../token", "a/b", "a\x00", "é", "x" * 999])
def test_a_malformed_code_is_no_path(tmp_path: Path, code: str) -> None:
    local_instance.write_token(tmp_path)
    assert not local_instance.redeem_link_code(tmp_path, code)
    assert local_instance.read_token(tmp_path)


def test_a_start_voids_earlier_codes_and_tokens(tmp_path: Path) -> None:
    first = local_instance.write_token(tmp_path)
    code = local_instance.mint_link_code(tmp_path)
    second = local_instance.write_token(tmp_path)
    assert first != second
    assert local_instance.read_token(tmp_path) == second
    assert not local_instance.redeem_link_code(tmp_path, code)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_files_are_private(tmp_path: Path) -> None:
    data_dir = tmp_path / "new" / "data"
    local_instance.write_token(data_dir)
    code = local_instance.mint_link_code(data_dir)
    codes = data_dir / "link-codes"
    name = hashlib.sha256(code.encode()).hexdigest()
    assert _mode(data_dir / "token") == 0o600
    assert _mode(codes / name) == 0o600
    assert _mode(codes) == _mode(data_dir) == 0o700
    assert sorted(p.name for p in data_dir.iterdir()) == ["link-codes", "token"]
    assert (codes / name).read_bytes() == b""


def test_planted_links_are_not_followed(tmp_path: Path) -> None:
    data_dir, elsewhere = tmp_path / "data", tmp_path / "elsewhere"
    data_dir.mkdir()
    elsewhere.mkdir()
    planted = elsewhere / "planted"
    planted.write_text("p" * 43)

    (data_dir / "token").symlink_to(planted)
    assert local_instance.read_token(data_dir) is None
    local_instance.write_token(data_dir)
    assert planted.read_text() == "p" * 43
    assert not (data_dir / "token").is_symlink()

    (data_dir / "link-codes").rmdir()
    (data_dir / "link-codes").symlink_to(elsewhere)
    for act in (local_instance.mint_link_code, local_instance.write_token):
        with pytest.raises(NotADirectoryError):
            act(data_dir)
    name = hashlib.sha256(b"abc").hexdigest()
    (elsewhere / name).touch()
    assert not local_instance.redeem_link_code(data_dir, "abc")
    assert (elsewhere / name).exists()


@pytest.mark.parametrize("content", [None, "", "short", "has space " * 5])
def test_a_missing_or_broken_token_stops_the_app(tmp_path: Path, content) -> None:
    if content is not None:
        (tmp_path / "token").write_text(content)
    with pytest.raises(RuntimeError, match="token"):
        _local(tmp_path)


@pytest.mark.parametrize(
    ("base", "path", "expected"),
    [
        ("http://h:1/", "/", "http://h:1/?token=s"),
        ("http://h:1", "projects/x", "http://h:1/projects/x?token=s"),
        ("http://h:1/", "/p?a=1", "http://h:1/p?a=1&token=s"),
        ("http://h:1/", "/p#top", "http://h:1/p?token=s#top"),
    ],
)
def test_open_url(base: str, path: str, expected: str) -> None:
    assert local_instance.open_url(base, path, "s") == expected


def test_the_access_log_holds_no_token(client, token, caplog) -> None:
    """The record shape of uvicorn's access line."""
    log = logging.getLogger("uvicorn.access")
    code = "c" * 43
    target = f"/p?a=1&token={token}&%74oken={quote(code)}&b=2"
    with caplog.at_level(logging.INFO, logger=log.name):
        log.addHandler(caplog.handler)
        try:
            log.info('%s - "%s %s HTTP/%s" %d', "c:1", "GET", target, "1.1", 303)
        finally:
            log.removeHandler(caplog.handler)
    message = caplog.records[-1].getMessage()
    assert token not in message
    assert code not in message
    assert "/p?a=1&token=***&token=***&b=2" in message


def test_server_mode_has_no_token_check() -> None:
    settings = settings_override(
        mode="server",
        infra={
            "database_url": POSTGRES_URL,
            "redis_url": REDIS_URL,
            "ratelimit_enabled": False,
        },
    )
    app = create_app(settings, serve_file_host=False)
    assert LocalTokenMiddleware not in {m.cls for m in app.user_middleware}
    assert TestClient(app).get(OPENAPI).status_code == 200
