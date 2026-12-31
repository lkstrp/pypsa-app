"""HTTP-seam tests for the feedback relay: the dialog's report goes to the
console sink with the server-side context added, and the sink's answer comes back."""

import json
import re
import socket
from collections.abc import Callable

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.api.routes.feedback import router as feedback_router
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import LOCAL_BASE_URL, build, paths
from tests.support.feedback_sink import StubSink
from tests.support.ratelimit import limit_tiers
from tests.support.settings import settings_override
from tests.support.users import add_alice, admin_user, authenticate_as

PATH = f"{API_V1_PREFIX}/feedback"
EXPENSIVE_PATH = f"{API_V1_PREFIX}/expensive-probe"

probe_router = APIRouter()


@probe_router.get("/expensive-probe", dependencies=[Depends(rate_limit_expensive)])
def _expensive_probe() -> None:
    pass


ENVIRONMENT = {
    "viewport": {"width": 1280, "height": 720, "device_pixel_ratio": 2.0},
    "webgl": {"webgl2": True, "renderer": "ANGLE (Apple, M1)"},
    "theme": "dark",
    "project_id": "p1",
    "network_id": None,
    "map": {
        "center": [13.4, 52.5],
        "zoom": 5.5,
        "layers": [{"id": "buses", "type": "circle", "visible": True}],
    },
    "recent_routes": ["/", "/chat"],
}

REPORT = {
    "kind": "bug",
    "comment": "the map is blank",
    "contact": "me@example.org",
    "context": {
        "route": "/chat",
        "user_agent": "pytest",
        "session_id": "5f0c1c3e-6c0a-4a43-9d3e-0d7d3e0f9a11",
    },
    "diagnostics": {
        "client_errors": [{"at": "t", "kind": "error", "message": "boom"}],
        "api_failures": [
            {
                "at": "t",
                "method": "GET",
                "path": "/x",
                "status": 500,
                "request_id": None,
            }
        ],
        "snapshot": {"messages": []},
        "environment": ENVIRONMENT,
        "client_warnings": [{"at": "t", "kind": "warn", "message": "hmm"}],
    },
    "images": [{"name": "a.png", "media_type": "image/png", "data": "AAAA"}],
}

# One byte over the dialog's 256 KB snapshot budget, as compact JSON.
BIG = {"messages": ["x" * (256 * 1024 - len('{"messages":[""]}') + 1)]}


@pytest.fixture
def settings_overrides(stub_sink: StubSink) -> dict[str, object]:
    return {
        "mode": "server",
        "infra": {"feedback_sink": stub_sink.url, "telemetry_salt": "test-salt"},
    }


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((feedback_router, API_V1_PREFIX), (probe_router, API_V1_PREFIX))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def test_forwarded_body_matches_the_contract(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    response = client.post(PATH, json=REPORT)

    assert response.status_code == 201
    assert response.json() == {"id": "11111111-1111-1111-1111-111111111111"}
    (request,) = stub_sink.requests
    body = request.body
    assert body["kind"] == "bug"
    assert body["comment"] == REPORT["comment"]
    assert body["contact"] == REPORT["contact"]
    assert body["images"] == REPORT["images"]
    assert (
        body["diagnostics"]["client_errors"] == REPORT["diagnostics"]["client_errors"]
    )
    context = body["context"]
    assert context["route"] == "/chat"
    assert context["user_agent"] == "pytest"
    assert context["session_id"] == REPORT["context"]["session_id"]
    assert context["service_name"] == "pypsa-app"
    assert context["mode"] == "server"
    assert context["app_version"] == __version__


def test_forwarded_body_carries_environment_and_warnings(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    client.post(PATH, json=REPORT)

    diagnostics = stub_sink.requests[0].body["diagnostics"]
    assert diagnostics["environment"] == ENVIRONMENT
    assert diagnostics["client_warnings"] == REPORT["diagnostics"]["client_warnings"]


def test_server_mode_keeps_environment_and_warnings(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    client.post(PATH, json=REPORT)

    body = stub_sink.requests[0].body
    assert re.fullmatch(r"[0-9a-f]{32}", body["context"]["user_hash"])
    assert body["diagnostics"]["snapshot"] is None
    assert body["diagnostics"]["environment"] == ENVIRONMENT
    assert len(body["diagnostics"]["client_warnings"]) == 1


def test_a_report_without_the_new_keys_is_accepted(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    import copy

    report = copy.deepcopy(REPORT)
    del report["diagnostics"]["environment"]
    del report["diagnostics"]["client_warnings"]

    assert client.post(PATH, json=report).status_code == 201
    diagnostics = stub_sink.requests[0].body["diagnostics"]
    assert diagnostics["environment"] is None
    assert diagnostics["client_warnings"] == []


def test_long_user_agent_is_cut_not_refused(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    import copy

    report = copy.deepcopy(REPORT)
    report["context"]["user_agent"] = "u" * 2000

    assert client.post(PATH, json=report).status_code == 201
    (request,) = stub_sink.requests
    assert request.body["context"]["user_agent"] == "u" * 512


def test_long_diagnostics_text_is_cut_to_its_limit(
    client: TestClient, stub_sink: StubSink
) -> None:
    environment = {
        **ENVIRONMENT,
        "webgl": {"webgl2": True, "renderer": "r" * 257},
        "map": {
            **ENVIRONMENT["map"],
            "layers": [{"id": "l" * 257, "type": "circle", "visible": True}],
        },
        "recent_routes": ["a" * 2049],
    }
    diagnostics = {**REPORT["diagnostics"], "environment": environment}

    response = client.post(PATH, json={**REPORT, "diagnostics": diagnostics})

    assert response.status_code == 201
    sent = stub_sink.requests[0].body["diagnostics"]["environment"]
    assert sent["webgl"]["renderer"] == "r" * 256
    assert sent["map"]["layers"][0]["id"] == "l" * 256
    assert sent["recent_routes"] == ["a" * 2048]


def test_service_name_follows_otel_service_name(
    client: TestClient,
    stub_sink: StubSink,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_SERVICE_NAME", "pypsa-app-staging")

    client.post(PATH, json=REPORT)

    assert stub_sink.requests[0].body["context"]["service_name"] == "pypsa-app-staging"


def test_server_mode_adds_a_hash_and_drops_the_snapshot(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    client.post(PATH, json=REPORT)

    body = stub_sink.requests[0].body
    assert re.fullmatch(r"[0-9a-f]{32}", body["context"]["user_hash"])
    assert body["diagnostics"]["snapshot"] is None


def test_server_mode_drops_an_oversized_snapshot_before_validation(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    report = {**REPORT, "diagnostics": {**REPORT["diagnostics"], "snapshot": BIG}}

    response = client.post(PATH, json=report)

    assert response.status_code == 201
    assert stub_sink.requests[0].body["diagnostics"]["snapshot"] is None


def test_hash_is_null_without_a_salt(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    settings_override(infra={"telemetry_salt": None})

    client.post(PATH, json=REPORT)

    assert stub_sink.requests[0].body["context"]["user_hash"] is None


def _sign_in_as(db: Session, email: str) -> None:
    admin = admin_user(db)
    admin.email = email
    db.commit()


def test_staff_user_is_named_as_reporter_case_insensitively(
    client: TestClient,
    stub_sink: StubSink,
    db: Session,
    settings_overrides: dict[str, object],
) -> None:
    _sign_in_as(db, "Staff@Example.org")
    settings_override(
        infra={
            **settings_overrides["infra"],
            "feedback_staff": "other@example.org, STAFF@example.ORG ,",
        },
    )

    client.post(PATH, json=REPORT)

    context = stub_sink.requests[0].body["context"]
    assert context["reporter"] == "Staff@Example.org"
    assert re.fullmatch(r"[0-9a-f]{32}", context["user_hash"])


@pytest.mark.parametrize("staff", ["other@example.org", "", ","])
def test_reporter_is_absent_for_non_staff_or_empty_list(
    client: TestClient,
    stub_sink: StubSink,
    db: Session,
    settings_overrides: dict[str, object],
    staff: str,
) -> None:
    _sign_in_as(db, "staff@example.org")
    settings_override(infra={**settings_overrides["infra"], "feedback_staff": staff})

    client.post(PATH, json=REPORT)

    context = stub_sink.requests[0].body["context"]
    assert "reporter" not in context
    assert re.fullmatch(r"[0-9a-f]{32}", context["user_hash"])


def test_reporter_is_absent_by_default(
    client: TestClient,
    stub_sink: StubSink,
    db: Session,
) -> None:
    _sign_in_as(db, "staff@example.org")

    client.post(PATH, json=REPORT)

    assert "reporter" not in stub_sink.requests[0].body["context"]


def test_bearer_is_sent_when_configured(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    client.post(PATH, json=REPORT)
    settings_override(infra={"feedback_sink_token": "receiver-token"})
    client.post(PATH, json=REPORT)

    first, second = stub_sink.requests
    assert "authorization" not in first.headers
    assert second.headers["authorization"] == "Bearer receiver-token"


def test_otlp_bearer_is_not_sent_to_the_sink(
    client: TestClient,
    stub_sink: StubSink,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20collector-secret"
    )
    client.post(PATH, json=REPORT)

    assert "authorization" not in stub_sink.requests[0].headers


def test_console_429_passes_through_with_retry_after(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    stub_sink.status = 429
    stub_sink.headers = {"Retry-After": "120"}
    stub_sink.body = b'{"detail": "slow down"}'

    response = client.post(PATH, json=REPORT)

    assert response.status_code == 429
    assert response.json() == {"detail": "slow down"}
    assert response.headers["retry-after"] == "120"


@pytest.mark.parametrize("status", [204, 200])
def test_an_empty_success_from_the_console_is_a_bodyless_204(
    client: TestClient,
    stub_sink: StubSink,
    status: int,
) -> None:
    stub_sink.status = status
    stub_sink.body = b""

    response = client.post(PATH, json=REPORT)

    assert response.status_code == 204
    assert response.content == b""


def test_console_401_becomes_502(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    """A 401 would read as an expired session and send the browser to /login."""
    stub_sink.status = 401
    stub_sink.body = b'{"detail": "unauthorized"}'

    response = client.post(PATH, json=REPORT)

    assert response.status_code == 502
    assert "detail" in response.json()


def test_a_non_json_console_body_gets_a_fallback(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    stub_sink.status = 500
    stub_sink.body = b"<html>oops</html>"

    response = client.post(PATH, json=REPORT)

    assert response.status_code == 500
    assert "detail" in response.json()


def test_unreachable_sink_is_502(client: TestClient) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    settings_override(infra={"feedback_sink": f"http://127.0.0.1:{port}/api/feedback"})

    response = client.post(PATH, json=REPORT)

    assert response.status_code == 502
    assert "detail" in response.json()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(extra="x"),
        lambda r: r["context"].update(user_hash="a" * 32),
        lambda r: r["context"].update(reporter="staff@example.org"),
        lambda r: r["diagnostics"].update(extra=1),
        lambda r: r["images"][0].update(extra=1),
        lambda r: r.update(comment=""),
        lambda r: r.update(images=[REPORT["images"][0]] * 4),
        lambda r: r["context"].update(route="/" * 2049),
        lambda r: r["diagnostics"]["client_errors"][0].update(message="m" * 4001),
        lambda r: r["diagnostics"]["client_errors"][0].update(kind="k" * 33),
        lambda r: r["diagnostics"]["client_errors"][0].update(at="t" * 65),
        lambda r: r["diagnostics"]["api_failures"][0].update(at="t" * 65),
        lambda r: r["diagnostics"]["api_failures"][0].update(path="/" * 2049),
        lambda r: r["diagnostics"]["api_failures"][0].update(method="G" * 2049),
        lambda r: r["diagnostics"]["api_failures"][0].update(request_id="r" * 257),
        lambda r: r["diagnostics"]["environment"].update(extra=1),
        lambda r: r["diagnostics"]["environment"].update(recent_routes=["/"] * 11),
        lambda r: r["diagnostics"].update(
            client_warnings=[{"at": "t", "kind": "warn", "message": "w"}] * 51
        ),
    ],
)
def test_bad_shapes_are_422(
    client: TestClient,
    stub_sink: StubSink,
    mutate: Callable[[dict], object],
) -> None:
    import copy

    report = copy.deepcopy(REPORT)
    mutate(report)

    assert client.post(PATH, json=report).status_code == 422
    assert stub_sink.requests == []


def test_route_is_absent_when_the_sink_is_unset() -> None:
    app = build(infra={"feedback_sink": ""})

    client = TestClient(app, base_url=LOCAL_BASE_URL)
    assert PATH not in paths(app)
    # The static catch-all answers every unrouted POST the same way.
    unrouted = client.post(f"{API_V1_PREFIX}/no-such-route", json=REPORT)
    assert client.post(PATH, json=REPORT).status_code == unrouted.status_code
    assert unrouted.status_code in (404, 405)


def test_route_is_mounted_when_the_sink_is_set() -> None:
    app = build(infra={"feedback_sink": "http://127.0.0.1:1/api/feedback"})

    assert PATH in paths(app)


class TestLocalMode:
    @pytest.fixture
    def settings_overrides(self, stub_sink: StubSink) -> dict[str, object]:
        return {
            "mode": "local",
            "infra": {"feedback_sink": stub_sink.url, "telemetry_salt": "test-salt"},
        }

    def test_local_mode_adds_no_hash_and_keeps_the_snapshot(
        self,
        client: TestClient,
        stub_sink: StubSink,
    ) -> None:
        client.post(PATH, json=REPORT)

        body = stub_sink.requests[0].body
        assert body["context"]["mode"] == "local"
        assert body["context"]["user_hash"] is None
        assert body["diagnostics"]["snapshot"] == {"messages": []}

    def test_a_snapshot_over_256_kb_is_422(
        self,
        client: TestClient,
        stub_sink: StubSink,
    ) -> None:
        diagnostics = {**REPORT["diagnostics"], "snapshot": BIG}
        report = {**REPORT, "diagnostics": diagnostics}

        assert client.post(PATH, json=report).status_code == 422
        assert stub_sink.requests == []

    def test_a_snapshot_at_the_limits_is_forwarded(
        self,
        client: TestClient,
        stub_sink: StubSink,
    ) -> None:
        keys = {str(i).rjust(255, "k"): 0 for i in range(99)}
        filler = 256 * 1024 - len(json.dumps({**keys, "f": ""}, separators=(",", ":")))
        snapshot = {**keys, "f": "x" * filler}
        diagnostics = {**REPORT["diagnostics"], "snapshot": snapshot}

        response = client.post(PATH, json={**REPORT, "diagnostics": diagnostics})

        assert response.status_code == 201
        assert stub_sink.requests[0].body["diagnostics"]["snapshot"] == snapshot

    @pytest.mark.parametrize(
        "snapshot",
        [{str(i): 0 for i in range(101)}, {"k" * 256: 0}],
        ids=["too-many-keys", "long-key"],
    )
    def test_a_snapshot_with_unbounded_keys_is_422(
        self,
        client: TestClient,
        stub_sink: StubSink,
        snapshot: dict[str, int],
    ) -> None:
        diagnostics = {**REPORT["diagnostics"], "snapshot": snapshot}

        response = client.post(PATH, json={**REPORT, "diagnostics": diagnostics})

        assert response.status_code == 422
        assert stub_sink.requests == []


def test_a_long_past_route_is_not_refused(client: TestClient) -> None:
    """One overlong past route must not block a report from a valid route."""
    import copy

    report = copy.deepcopy(REPORT)
    report["diagnostics"]["environment"]["recent_routes"] = ["/" + "a" * 2048, "/chat"]

    assert client.post(PATH, json=report).status_code == 201


def test_a_long_layer_id_is_not_refused(client: TestClient) -> None:
    """A map layer id has no length cap, so diagnostics must not refuse one."""
    import copy

    report = copy.deepcopy(REPORT)
    report["diagnostics"]["environment"]["map"]["layers"][0]["id"] = "l" * 257

    assert client.post(PATH, json=report).status_code == 201


def test_a_map_without_a_camera_is_forwarded(
    client: TestClient, stub_sink: StubSink
) -> None:
    """An open map that was never fitted has no camera yet."""
    import copy

    report = copy.deepcopy(REPORT)
    report["diagnostics"]["environment"]["map"].update(center=None, zoom=None)

    assert client.post(PATH, json=report).status_code == 201
    forwarded = stub_sink.requests[0].body["diagnostics"]["environment"]["map"]
    assert forwarded["center"] is None
    assert forwarded["zoom"] is None


def _assistant_report(**assistant: object) -> dict[str, object]:
    block = {
        "message_id": "7a1c1c3e-6c0a-4a43-9d3e-0d7d3e0f9a22",
        "tool_calls": [
            {"name": "show_on_stage", "args": '{"a": 1}', "error": None},
            {"name": "query", "args": "{}", "error": "boom"},
        ],
        **assistant,
    }
    diagnostics = {**REPORT["diagnostics"], "assistant": block}
    return {**REPORT, "origin": "assistant", "diagnostics": diagnostics}


def test_an_assistant_report_reaches_the_sink_unchanged(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    report = _assistant_report()

    assert client.post(PATH, json=report).status_code == 201

    body = stub_sink.requests[0].body
    assert body["origin"] == "assistant"
    assert body["diagnostics"]["assistant"] == report["diagnostics"]["assistant"]


def test_a_report_without_origin_forwards_null(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    client.post(PATH, json=REPORT)

    body = stub_sink.requests[0].body
    assert body["origin"] is None
    assert body["diagnostics"]["assistant"] is None


def test_oversized_tool_text_is_cut_not_refused(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    call = {"name": "q", "args": "a" * 5000, "error": "e" * 5000}
    report = _assistant_report(tool_calls=[call])

    assert client.post(PATH, json=report).status_code == 201

    (sent,) = stub_sink.requests[0].body["diagnostics"]["assistant"]["tool_calls"]
    assert sent["args"] == "a" * 2000
    assert sent["error"] == "e" * 2000


def test_eleven_tool_calls_are_422(client: TestClient) -> None:
    call = {"name": "q", "args": "{}", "error": None}

    response = client.post(PATH, json=_assistant_report(tool_calls=[call] * 11))

    assert response.status_code == 422


def test_an_unknown_key_in_the_assistant_block_is_422(client: TestClient) -> None:
    assert client.post(PATH, json=_assistant_report(extra=1)).status_code == 422


def test_server_mode_hashes_and_drops_the_snapshot_for_an_assistant_report(
    client: TestClient,
    stub_sink: StubSink,
) -> None:
    client.post(PATH, json=_assistant_report())

    body = stub_sink.requests[0].body
    assert re.fullmatch(r"[0-9a-f]{32}", body["context"]["user_hash"])
    assert body["diagnostics"]["snapshot"] is None


def test_reports_past_the_feedback_tier_are_429_per_user(
    app: FastAPI,
    client: TestClient,
    db: Session,
    stub_sink: StubSink,
) -> None:
    limit_tiers(app, feedback="2/hour", expensive="1/minute")

    # A report the console refuses counts too.
    stub_sink.status = 500
    assert client.post(PATH, json=REPORT).status_code == 500
    stub_sink.status = 201
    assert client.post(PATH, json=REPORT).status_code == 201

    refused = client.post(PATH, json=REPORT)
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) > 0
    # The client appends the wait itself.
    assert refused.json() == {"detail": "Too many feedback reports."}
    assert len(stub_sink.requests) == 2

    assert client.get(EXPENSIVE_PATH).status_code == 200

    authenticate_as(app, add_alice(db))
    assert client.post(PATH, json=REPORT).status_code == 201
