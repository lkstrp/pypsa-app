"""The api refuses a body over its limit before any route code runs."""

import json
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import starlette.formparsers
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage
from sqlalchemy.orm import Session

from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.auth.sign_ins import end_sign_in
from pypsa_app.backend.models import Project, Run, RunStatus, UserStatus
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.settings import API_V1_PREFIX, SESSION_COOKIE_NAME, current
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.app import LOCAL_BASE_URL, build, build_authenticated
from tests.support.asgi import answer_unread
from tests.support.feedback_sink import StubSink
from tests.support.git import mark_checkout
from tests.support.settings import settings_override
from tests.support.sign_ins import sign_in
from tests.support.users import GOOD_PASSWORD, add_alice, add_project, add_user

MIB = 1024 * 1024
ANY = uuid.UUID(int=7)
NETWORKS = f"{API_V1_PREFIX}/projects/{ANY}/networks/upload"
FILES = f"{API_V1_PREFIX}/projects/{ANY}/workdir/files"
UPLOADS = pytest.mark.parametrize("path", [NETWORKS, FILES], ids=["network", "file"])
FORM = "multipart/form-data; boundary=x"
FILE_PART = (
    b'--x\r\nContent-Disposition: form-data; name="path"\r\n\r\nbig.bin\r\n'
    b'--x\r\nContent-Disposition: form-data; name="file"; filename="big.bin"\r\n\r\n'
)


@pytest.fixture
def settings_overrides(stub_sink: StubSink) -> dict[str, object]:
    return {
        "mode": "server",
        "networks": {"max_upload_size_mb": 1},
        "infra": {
            "redis_url": "redis://:pw@localhost:6379/0",
            "ratelimit_enabled": False,
            "feedback_sink": stub_sink.url,
            "telemetry_salt": "test-salt",
        },
    }


@pytest.fixture
def app(db: Session) -> FastAPI:
    """The real app over `db`, where only a session cookie signs in."""
    return build()


@pytest.fixture
def no_db_app() -> FastAPI:
    """The real app with auth on and a database no one may ask."""
    return build_authenticated(networks={"max_upload_size_mb": 1})


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url=LOCAL_BASE_URL)


@pytest.fixture
def project(db: Session, client: TestClient) -> Project:
    """A project of alice, who is signed in on `client`."""
    alice = add_alice(db)
    project = add_project(db, alice)
    project.workflow_sha = "a" * 40
    db.commit()
    mark_checkout(project_dir(project))
    client.cookies.set(SESSION_COOKIE_NAME, sign_in(alice.id))
    return project


def _upload(client: TestClient, project: Project, size: int) -> int:
    return client.post(
        f"{API_V1_PREFIX}/projects/{project.id}/workdir/files",
        data={"path": "big.bin"},
        files={"file": ("big.bin", b"x" * size, "application/octet-stream")},
    ).status_code


def _run_token(db: Session, project: Project) -> str:
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="wf", status=RunStatus.RUNNING
    )
    db.add(run)
    db.commit()
    token = mint_run_token(db, run.id)
    db.commit()
    return token


@UPLOADS
async def test_a_declared_oversized_upload_is_a_413_without_a_login(
    no_db_app: FastAPI, path: str
) -> None:
    answer = await answer_unread(
        no_db_app,
        "POST",
        path,
        {"content-type": FORM, "content-length": str(2 * MIB + 1)},
    )

    assert answer.status == 413
    assert answer.body == b'{"detail":"File too large. Maximum: 1 MB"}'


@UPLOADS
async def test_an_undeclared_upload_without_a_login_is_a_401_unread(
    app: FastAPI, path: str
) -> None:
    answer = await answer_unread(app, "POST", path, {"content-type": FORM})

    assert answer.status == 401


async def test_an_upload_of_a_pending_user_is_a_403_unread(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db, password=GOOD_PASSWORD)
    secret = sign_in(user.id)
    user.status = UserStatus.PENDING
    db.commit()

    answer = await answer_unread(
        app,
        "POST",
        NETWORKS,
        {"content-type": FORM, "cookie": f"{SESSION_COOKIE_NAME}={secret}"},
    )

    assert answer.status == 403
    assert b'"code":"account_pending"' in answer.body


async def test_a_sign_in_that_ends_during_the_upload_writes_nothing(
    app: FastAPI, client: TestClient, db: Session, project: Project
) -> None:
    secret = client.cookies[SESSION_COOKIE_NAME]

    async def chunks() -> AsyncIterator[bytes]:
        yield FILE_PART
        end_sign_in(db, secret)
        db.commit()
        yield b"x\r\n--x--\r\n"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=LOCAL_BASE_URL,
        cookies=dict(client.cookies),
    ) as http:
        response = await http.post(
            f"{API_V1_PREFIX}/projects/{project.id}/workdir/files",
            content=chunks(),
            headers={"content-type": FORM},
        )

    assert response.status_code == 401
    assert not (project_dir(project) / "big.bin").exists()


@pytest.mark.parametrize("route", ["networks/upload", "workdir/files"])
async def test_a_chunked_upload_over_the_limit_spools_no_more_than_the_limit(
    app: FastAPI,
    client: TestClient,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    spooled: list[int] = []

    class Recorder(tempfile.SpooledTemporaryFile):
        def write(self, data: bytes) -> int:
            spooled.append(len(data))
            return super().write(data)

    monkeypatch.setattr(starlette.formparsers, "SpooledTemporaryFile", Recorder)

    async def chunks() -> AsyncIterator[bytes]:
        yield FILE_PART
        for _ in range(40):
            yield b"x" * (MIB // 8)
        yield b"\r\n--x--\r\n"

    # Not `TestClient`, which joins the chunks before it sends them.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=LOCAL_BASE_URL,
        cookies=dict(client.cookies),
    ) as http:
        response = await http.post(
            f"{API_V1_PREFIX}/projects/{project.id}/{route}",
            content=chunks(),
            headers={"content-type": FORM},
        )

    assert response.status_code == 413
    assert response.json() == {"detail": "File too large. Maximum: 1 MB"}
    assert 0 < sum(spooled) <= 2 * MIB


def test_a_file_of_the_configured_size_passes_and_the_setting_is_live(
    client: TestClient, project: Project
) -> None:
    assert _upload(client, project, MIB) == 201
    assert _upload(client, project, 3 * MIB) == 413

    settings_override(networks={"max_upload_size_mb": 3})

    assert _upload(client, project, 3 * MIB) == 201


@UPLOADS
@pytest.mark.parametrize(
    "content_type",
    [
        "multipart/form-data; charset=punycode; boundary=x",
        'multipart/form-data; charset="punycode"; boundary=x',
        "Multipart/Form-Data; CHARSET=PUNYCODE; boundary=x",
        "multipart/form-data; charset=utf-8; charset=punycode; boundary=x",
        "multipart/form-data; charset=; boundary=x",
    ],
    ids=["plain", "quoted", "upper", "second", "empty"],
)
async def test_another_multipart_charset_is_a_415_without_a_login(
    no_db_app: FastAPI, path: str, content_type: str
) -> None:
    answer = await answer_unread(
        no_db_app, "POST", path, {"content-type": content_type}
    )

    assert answer.status == 415
    assert answer.body == b'{"detail":"Multipart text must be UTF-8"}'


@pytest.mark.parametrize("charset", ["", "; charset=UTF-8", '; charset="utf8"'])
def test_utf_8_multipart_text_passes(
    client: TestClient, project: Project, charset: str
) -> None:
    response = client.post(
        f"{API_V1_PREFIX}/projects/{project.id}/workdir/files",
        content=FILE_PART + b"x\r\n--x--\r\n",
        headers={"content-type": FORM + charset},
    )

    assert response.status_code == 201, response.text


@pytest.mark.parametrize(
    ("method", "path"), [("POST", "/auth/login"), ("GET", "/version/")]
)
def test_a_json_body_over_1_mib_is_a_413_without_a_login(
    no_db_app: FastAPI, method: str, path: str
) -> None:
    def chunks() -> Iterator[bytes]:
        yield b" " * MIB
        yield b" "

    client = TestClient(no_db_app, base_url=LOCAL_BASE_URL)
    url = f"{API_V1_PREFIX}{path}"
    headers = {"content-type": "application/json"}
    declared = client.request(method, url, content=b" " * (MIB + 1), headers=headers)
    chunked = client.request(method, url, content=chunks(), headers=headers)

    for response in (declared, chunked):
        assert response.status_code == 413
        assert response.json() == {"detail": "Request body too large. Maximum: 1 MB"}


@pytest.mark.parametrize("caller", ["run-token", "session"])
def test_a_large_snapshot_of_a_known_caller_reaches_its_route(
    app: FastAPI, client: TestClient, project: Project, db: Session, caller: str
) -> None:
    headers = {}
    if caller == "run-token":
        client = TestClient(app, base_url=LOCAL_BASE_URL)
        headers = {"authorization": f"Bearer {_run_token(db, project)}"}

    response = client.post(
        f"{API_V1_PREFIX}/store/projects/{project.id}/snapshots",
        json={"cause": "x" * (2 * MIB)},
        headers=headers,
    )

    # The route's own check of the fields, which only a read body gets to.
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", f"/store/projects/{ANY}/snapshots"), ("PUT", "/store/pointers/name")],
)
@pytest.mark.parametrize("headers", [{}, {"authorization": "Bearer nope"}])
async def test_a_store_list_of_an_unknown_caller_is_a_401_unread(
    app: FastAPI, method: str, path: str, headers: dict[str, str]
) -> None:
    answer = await answer_unread(app, method, f"{API_V1_PREFIX}{path}", headers)

    assert answer.status == 401


def test_an_escaped_report_of_full_length_passes(
    client: TestClient, project: Project
) -> None:
    # `json.dumps` escapes each character to six bytes, 1.2 MB in all.
    report = {"kind": "report", "name": "R", "body": {"markdown": "\u98a8" * 200_000}}

    response = client.post(
        f"{API_V1_PREFIX}/projects/{project.id}/documents",
        content=json.dumps(report),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 201, response.text


async def test_refused_callers_count_against_the_default_rate_limit(
    app: FastAPI,
) -> None:
    infra = current().infra.model_copy(update={"ratelimit_default": "2/minute"})
    app.state.rate_limiter = build_rate_limiter(infra, MemoryStorage())

    answers = [
        await answer_unread(app, "POST", NETWORKS, {"content-type": FORM})
        for _ in range(3)
    ]

    assert [answer.status for answer in answers] == [401, 401, 429]


def test_a_feedback_report_with_three_full_images_passes(
    client: TestClient, project: Project, stub_sink: StubSink
) -> None:
    image = {"name": "a.png", "media_type": "image/png", "data": "A" * 2796204}
    report = {
        "kind": "bug",
        "comment": "blank",
        "contact": None,
        "context": {"route": "/", "user_agent": "pytest", "session_id": None},
        "diagnostics": {"client_errors": [], "api_failures": [], "snapshot": None},
        "images": [image] * 3,
    }

    response = client.post(f"{API_V1_PREFIX}/feedback", json=report)

    assert response.status_code == 201, response.text
    assert len(stub_sink.requests[0].body["images"]) == 3


def test_a_413_carries_the_headers_of_every_answer(no_db_app: FastAPI) -> None:
    response = TestClient(no_db_app, base_url=LOCAL_BASE_URL).post(
        f"{API_V1_PREFIX}/auth/login", content=b" " * (MIB + 1)
    )

    assert response.status_code == 413
    assert response.headers["x-request-id"]
    assert response.headers["x-frame-options"]
    assert response.headers["cache-control"] == "private, no-store"
