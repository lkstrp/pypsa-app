"""The generic admin settings routes: list, write and reset one field."""

import logging

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.models import RuntimeSetting, UserRole
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.settings import CATEGORY_ORDER, settings
from tests.support.app import LOCAL_BASE_URL
from tests.support.settings import settings_override
from tests.support.users import add_user, anonymous, authenticate_as

URL = "/settings/instance"
LOCAL_URL = "/api/v1/settings/instance"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((settings_routes.router, "/settings"),)


@pytest.fixture
def client(app: FastAPI, db) -> TestClient:
    authenticate_as(app, add_user(db, role=UserRole.ADMIN))
    return TestClient(app, base_url=LOCAL_BASE_URL)


def _field(client: TestClient, name: str) -> dict:
    body = client.get(URL).json()
    return next(f for f in body["fields"] if f["name"] == name)


class TestList:
    def test_secret_value_and_default_are_hidden(self, client: TestClient) -> None:
        assert client.put(f"{URL}/agent.llm_api_key", json={"value": "sk-1"}).is_success

        field = _field(client, "agent.llm_api_key")

        assert field["is_set"] is True
        assert field["value"] is None
        assert field["default"] is None
        assert "sk-1" not in client.get(URL).text

    def test_the_database_url_is_hidden(self, client: TestClient) -> None:
        field = _field(client, "infra.database_url")

        assert field["is_set"] is True
        assert field["value"] is None
        assert field["default"] is None

    def test_secret_unset_reports_not_set(self, client: TestClient) -> None:
        assert _field(client, "agent.llm_api_key")["is_set"] is False

    def test_reports_source_class_and_lock(self, client: TestClient) -> None:
        settings_override(app={"map_style_url": "https://x.example/style"})
        client.put(f"{URL}/agent.dryrun_timeout", json={"value": 120})

        pinned = _field(client, "app.map_style_url")
        overridden = _field(client, "agent.dryrun_timeout")
        default = _field(client, "app.default_model")
        boot = _field(client, "networks.record_cache_size")

        assert (pinned["source"], pinned["locked"]) == ("env", True)
        assert (overridden["source"], overridden["locked"]) == ("override", False)
        assert overridden["value"] == 120
        assert overridden["editable"] == "live"
        assert (default["source"], default["locked"]) == ("default", False)
        assert (boot["editable"], boot["locked"]) == ("boot", True)

    def test_locked_by_names_the_variable_that_locks_the_field(
        self, client: TestClient
    ) -> None:
        settings_override(agent={"llm_api_key": "sk-env"})

        url = _field(client, "agent.llm_base_url")
        key = _field(client, "agent.llm_api_key")

        assert (url["locked"], url["source"]) == (True, "default")
        assert url["locked_by"] == "PYPSA_APP_AGENT_LLM_API_KEY"
        assert key["locked_by"] == "PYPSA_APP_AGENT_LLM_API_KEY"
        assert _field(client, "agent.dryrun_timeout")["locked_by"] is None
        assert _field(client, "networks.record_cache_size")["locked_by"] is None

    def test_categories_follow_the_fields(self, client: TestClient) -> None:
        body = client.get(URL).json()

        assert body["categories"]
        assert {f["category"] for f in body["fields"]} <= set(body["categories"])
        assert body["categories"] == [
            c for c in CATEGORY_ORDER if c in set(body["categories"])
        ]

    def test_local_mode_omits_server_only_fields(self, local_app: TestClient) -> None:
        names = {f["name"] for f in local_app.get(LOCAL_URL).json()["fields"]}

        assert "auth.session_ttl" not in names
        assert "agent.dryrun_timeout" in names


class TestWrite:
    def test_put_stores_the_value(self, client: TestClient) -> None:
        res = client.put(f"{URL}/agent.dryrun_timeout", json={"value": 99})

        assert res.status_code == 200
        assert res.json()["source"] == "override"
        assert res.json()["value"] == 99
        assert _field(client, "agent.dryrun_timeout")["value"] == 99

    def test_a_live_field_takes_effect_without_a_restart(
        self, client: TestClient
    ) -> None:
        res = client.put(
            f"{URL}/agent.llm_base_url", json={"value": "http://llm.example/v1"}
        )

        assert res.status_code == 200, res.text
        assert res.json()["pending_restart"] is False
        assert _field(client, "agent.llm_base_url")["value"] == "http://llm.example/v1"
        assert settings.agent.llm_base_url == "http://llm.example/v1"

    @pytest.mark.parametrize("verb", ["put", "delete"])
    def test_a_changed_address_answers_with_the_cleared_credential(
        self, client: TestClient, verb: str
    ) -> None:
        client.put(f"{URL}/auth.smtp_host", json={"value": "mail.test"})
        client.put(f"{URL}/auth.smtp_password", json={"value": "pw-secret"})

        res = (
            client.put(f"{URL}/auth.smtp_host", json={"value": "other.test"})
            if verb == "put"
            else client.delete(f"{URL}/auth.smtp_host")
        )

        assert res.status_code == 200, res.text
        assert res.json()["name"] == "auth.smtp_host"
        (cleared,) = res.json()["cleared"]
        assert cleared["name"] == "auth.smtp_password"
        assert cleared["is_set"] is False
        assert "pw-secret" not in res.text
        assert _field(client, "auth.smtp_password")["is_set"] is False

    def test_an_unrelated_edit_clears_nothing(self, client: TestClient) -> None:
        client.put(f"{URL}/auth.smtp_password", json={"value": "pw-secret"})

        res = client.put(
            f"{URL}/auth.smtp_from_address", json={"value": "a@example.org"}
        )

        assert res.json()["cleared"] == []
        assert _field(client, "auth.smtp_password")["is_set"] is True

    def test_restart_field_is_pending(self, client: TestClient) -> None:
        res = client.put(f"{URL}/runs.worker_runs", json={"value": 5})

        assert res.status_code == 200
        assert res.json()["editable"] == "restart"
        assert res.json()["pending_restart"] is True

    def test_delete_returns_to_default(self, client: TestClient) -> None:
        client.put(f"{URL}/agent.dryrun_timeout", json={"value": 99})

        res = client.delete(f"{URL}/agent.dryrun_timeout")

        assert res.status_code == 200
        assert res.json()["source"] == "default"

    def test_put_null_clears_the_override(self, client: TestClient) -> None:
        client.put(f"{URL}/agent.dryrun_timeout", json={"value": 99})

        res = client.put(f"{URL}/agent.dryrun_timeout", json={"value": None})

        assert res.status_code == 200
        assert res.json()["source"] == "default"

    def test_invalid_value_names_the_field(self, client: TestClient) -> None:
        res = client.put(f"{URL}/agent.dryrun_timeout", json={"value": 0})

        assert res.status_code == 422
        assert res.json()["detail"].startswith("agent.dryrun_timeout: ")
        assert "greater than" in res.json()["detail"]

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("networks.max_upload_size_mb", 0),
            ("auth.smtp_port", 70000),
            ("infra.chart_cache_ttl", 0),
            ("agent.exec_timeout", -1),
            ("auth.session_ttl", -1),
            ("auth.session_ttl", 10**30),
            ("agent.turn_timeout", 0),
            ("agent.exec_output_cap", -1),
            ("runs.sync_interval", 0),
            ("runs.max_duration", 0),
            ("auth.smtp_port", 0),
        ],
    )
    def test_out_of_range_number_is_refused(
        self, client: TestClient, name: str, value: int
    ) -> None:
        res = client.put(f"{URL}/{name}", json={"value": value})

        assert res.status_code == 422
        assert res.json()["detail"].startswith(f"{name}: ")

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("auth.smtp_port", 465),
            ("auth.session_ttl", 3600),
            ("runs.max_duration", 60),
            ("infra.chart_cache_ttl", 1),
            ("networks.max_upload_size_mb", 1),
            ("agent.exec_timeout", 1),
            ("agent.turn_timeout", 1),
            ("agent.exec_output_cap", 1),
            ("runs.sync_interval", 0.5),
        ],
    )
    def test_in_range_number_is_stored(
        self, client: TestClient, name: str, value: int
    ) -> None:
        res = client.put(f"{URL}/{name}", json={"value": value})

        assert res.status_code == 200, res.text
        assert res.json()["value"] == value

    @pytest.mark.parametrize(
        "name", ["billing.default_monthly_credit", "billing.signup_credit"]
    )
    def test_a_credit_over_the_cap_is_refused(
        self, app: FastAPI, client: TestClient, name: str
    ) -> None:
        res = TestClient(
            app, base_url=LOCAL_BASE_URL, raise_server_exceptions=False
        ).put(f"{URL}/{name}", json={"value": 10**30})

        assert res.status_code == 422
        assert "less than or equal" in res.json()["detail"]

    def test_pinned_field_is_refused(self, client: TestClient) -> None:
        settings_override(app={"map_style_url": "https://x.example/style"})

        res = client.put(f"{URL}/app.map_style_url", json={"value": "https://y"})

        assert res.status_code == 422
        assert res.json()["detail"] == (
            "app.map_style_url: pinned by the environment (PYPSA_APP_APP_MAP_STYLE_URL)"
        )

    def test_boot_field_is_refused(self, client: TestClient) -> None:
        res = client.put(f"{URL}/networks.record_cache_size", json={"value": 3})

        assert res.status_code == 422
        assert res.json()["detail"].startswith("networks.record_cache_size: ")

    @pytest.mark.parametrize("name", ["nope", "store_upstream", "store_lazy_min_bytes"])
    def test_unknown_name_is_refused(self, client: TestClient, name: str) -> None:
        for res in (
            client.put(f"{URL}/{name}", json={"value": 1}),
            client.delete(f"{URL}/{name}"),
        ):
            assert res.status_code == 422
            assert res.json()["detail"] == f"{name}: unknown setting"

    def test_an_old_flat_key_row_is_ignored_and_left_untouched(
        self, client: TestClient, db, caplog: pytest.LogCaptureFixture
    ) -> None:
        db.add(RuntimeSetting(key="store_lazy_min_bytes", value="99"))
        db.commit()

        with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
            res = client.delete(f"{URL}/store_lazy_min_bytes")

        assert res.status_code == 422
        assert res.json()["detail"] == "store_lazy_min_bytes: unknown setting"
        assert [r.key for r in db.query(RuntimeSetting).all()] == [
            "store_lazy_min_bytes"
        ]
        assert not [r for r in caplog.records if r.name == AUDIT_LOGGER]

    def test_out_of_scope_name_is_refused(self, local_app: TestClient) -> None:
        res = local_app.put(f"{LOCAL_URL}/auth.session_ttl", json={"value": 5})

        assert res.status_code == 422
        assert res.json()["detail"] == "auth.session_ttl: not valid in local mode"


class TestAuthorization:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", URL),
            ("PUT", f"{URL}/agent.dryrun_timeout"),
            ("DELETE", f"{URL}/agent.dryrun_timeout"),
        ],
    )
    def test_member_gets_403_and_anonymous_401(
        self, method: str, path: str, app: FastAPI, db
    ) -> None:
        body = {"value": 5} if method == "PUT" else None
        authenticate_as(app, add_user(db))
        assert TestClient(app).request(method, path, json=body).status_code == 403

        anonymous(app)
        assert TestClient(app).request(method, path, json=body).status_code == 401


@pytest.mark.parametrize(
    ("name", "value", "status"),
    [
        ("app.map_style_url", "https://" + "a" * (32_000 - 8), 200),
        ("app.map_style_url", "https://" + "a" * (32_001 - 8), 422),
        ("store.file_host_code_hosts", ["example.org"] * 1000, 200),
        ("store.file_host_code_hosts", ["example.org"] * 1001, 422),
        ("billing.backend_core_hour_rates", {f"b{i}": 1 for i in range(1000)}, 200),
        ("billing.backend_core_hour_rates", {f"b{i}": 1 for i in range(1001)}, 422),
        ("billing.backend_core_hour_rates", {"b" * 255: 1}, 200),
        ("billing.backend_core_hour_rates", {"b" * 256: 1}, 422),
    ],
    ids=[
        "string-at",
        "string-over",
        "list-at",
        "list-over",
        "map-at",
        "map-over",
        "key-at",
        "key-over",
    ],
)
def test_a_setting_value_has_size_limits(
    client: TestClient, name: str, value: object, status: int
) -> None:
    res = client.put(f"{URL}/{name}", json={"value": value})

    assert res.status_code == status, res.text[:500]
