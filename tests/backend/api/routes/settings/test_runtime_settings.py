"""The instance-wide assistant connection and curated-model routes, against the
in-process `fakellm_endpoint`.
"""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentModel, RuntimeSetting, UserRole
from pypsa_app.backend.services import llm, runtime_settings
from pypsa_app.backend.services.llm import catalogue
from tests.backend.api.routes.settings.helpers import API
from tests.support.agent_llm import seed_agent_models
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import settings_override
from tests.support.users import add_user, anonymous, authenticate_as


def _by_id(body: dict) -> dict[str, dict]:
    return {m["id"]: m for m in body["models"]}


# --- authorization (server mode) --------------------------------------------


SETTINGS_ROUTES = [
    ("GET", "/settings/agent-llm"),
    ("PUT", "/settings/agent-llm"),
    ("POST", "/settings/agent-llm/test"),
    ("GET", "/settings/agent-models"),
    ("PATCH", "/settings/agent-models"),
    ("POST", "/settings/agent-models/refresh"),
]


def _body_for(method: str) -> dict | None:
    if method in ("PUT", "POST"):
        return {"base_url": None}
    if method == "PATCH":
        return {"id": "some-model", "enabled": True}
    return None


class TestAuthorization:
    """The settings router alone at `/settings`, with the default settings."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {}

    @pytest.fixture
    def routers(self) -> tuple[tuple[APIRouter, str], ...]:
        return ((settings_routes.router, "/settings"),)

    @pytest.mark.parametrize(("method", "path"), SETTINGS_ROUTES)
    def test_settings_routes_refuse_anonymous(
        self, method: str, path: str, app: FastAPI
    ) -> None:
        anonymous(app)

        res = TestClient(app).request(method, path, json=_body_for(method))

        assert res.status_code == 401

    @pytest.mark.parametrize(("method", "path"), SETTINGS_ROUTES)
    def test_settings_routes_refuse_a_signed_in_non_admin(
        self, method: str, path: str, app: FastAPI, db
    ) -> None:
        authenticate_as(app, add_user(db))

        res = TestClient(app).request(method, path, json=_body_for(method))

        assert res.status_code == 403


# --- connection GET/PUT (local mode, synthetic admin) -----------------------


def test_get_shows_unconfigured_defaults(local_app: TestClient) -> None:
    res = local_app.get(f"{API}/settings/agent-llm")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["base_url"] == "https://openrouter.ai/api/v1"
    assert body["has_api_key"] is False
    assert body["configured"] is False


def test_get_agent_llm_never_leaks_the_key(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    put_res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-secret"},
    )

    assert "sk-secret" not in put_res.text
    assert put_res.json()["has_api_key"] is True

    get_res = local_app.get(f"{API}/settings/agent-llm")
    assert "sk-secret" not in get_res.text


def test_put_api_key_persists_and_survives_new_session(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]

    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-secret"},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["has_api_key"] is True
    assert body["configured"] is True
    with new_session() as db:
        stored = runtime_settings.load_overrides(db).values.get("agent.llm_api_key")
        assert stored == "sk-secret"


def test_saved_base_url_with_no_key_configures(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]

    res = local_app.put(f"{API}/settings/agent-llm", json={"base_url": endpoint.url})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["base_url"] == endpoint.url
    assert body["has_api_key"] is False
    # Ollama needs no key, so a stored base_url alone counts as configured
    # once the bootstrap has something to enable.
    assert body["configured"] is True


def test_put_omitted_field_is_untouched(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-1"},
    )

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-2"})

    assert res.status_code == 200, res.text
    assert res.json()["base_url"] == endpoint.url


def test_put_null_clears_override_back_to_env(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-secret"},
    )

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": None})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["has_api_key"] is False
    assert body["configured"] is False
    with new_session() as db:
        assert (
            runtime_settings.load_overrides(db).values.get("agent.llm_api_key") is None
        )


def test_put_blank_base_url_is_cleared_like_null(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    local_app.put(f"{API}/settings/agent-llm", json={"base_url": endpoint.url})

    res = local_app.put(f"{API}/settings/agent-llm", json={"base_url": "  "})

    assert res.status_code == 200, res.text
    assert res.json()["base_url"] == "https://openrouter.ai/api/v1"
    with new_session() as db:
        assert (
            runtime_settings.load_overrides(db).values.get("agent.llm_base_url") is None
        )


def test_put_to_a_pinned_base_url_is_422_naming_the_field(
    local_app: TestClient,
) -> None:
    settings_override(mode="local", agent={"llm_base_url": "http://pinned.example/v1"})

    res = local_app.put(
        f"{API}/settings/agent-llm", json={"base_url": "http://other.example/v1"}
    )

    assert res.status_code == 422, res.text
    assert "agent.llm_base_url" in res.text


def test_llm_settings_returns_exactly_the_connection_fields(
    local_app: TestClient,
) -> None:
    with new_session() as db:
        assert set(llm.llm_settings(db).model_dump()) == {
            "base_url",
            "has_api_key",
            "configured",
        }
    assert set(local_app.get(f"{API}/settings/agent-llm").json()) == {
        "base_url",
        "has_api_key",
        "configured",
    }


def test_save_connection_ignores_a_decision_model_key(local_app: TestClient) -> None:
    with new_session() as db:
        llm.save_connection(db, {"decision_model": "jev-1"}, actor="test")
        stored = {row.key for row in db.query(RuntimeSetting)}

    assert not any("decision" in key for key in stored)


# --- catalogue (env-only connection, stored read, bootstrap, refresh) --------


def test_env_only_connection_lists_fetched_models(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]

    res = env_app.post(f"{API}/settings/agent-models/refresh")

    assert res.status_code == 200, res.text
    ids = [m["id"] for m in res.json()["models"]]
    assert ids == ["llama3", "mistral"]


@pytest.mark.parametrize("query", ["", "?refresh=true"])
def test_reading_the_stored_list_calls_no_endpoint_and_writes_nothing(
    env_app: TestClient, endpoint: FakeEndpoint, query: str
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]

    empty = env_app.get(f"{API}/settings/agent-models{query}")

    assert empty.status_code == 200, empty.text
    assert empty.json()["models"] == []
    with new_session() as db:
        assert db.query(AgentModel).count() == 0

        seed_agent_models(db, "stored")

    res = env_app.get(f"{API}/settings/agent-models{query}")

    assert list(_by_id(res.json())) == ["stored"]
    assert endpoint.calls["n"] == 0
    with new_session() as db:
        assert [row.id for row in db.query(AgentModel)] == ["stored"]


def test_refresh_reports_a_refused_listing(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models_status = 401
    with new_session() as db:
        seed_agent_models(db, "stored")

    res = env_app.post(f"{API}/settings/agent-models/refresh")

    assert res.status_code == 200, res.text
    assert "401" in res.json()["error"]
    assert list(_by_id(res.json())) == ["stored"]


def test_refresh_without_a_connection_returns_the_stored_list(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    with new_session() as db:
        seed_agent_models(db, "stored")

    res = local_app.post(f"{API}/settings/agent-models/refresh")

    assert res.status_code == 200, res.text
    assert list(_by_id(res.json())) == ["stored"]
    assert endpoint.calls["n"] == 0


def test_the_probe_carries_the_saved_key_as_a_bearer_header(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-probe"},
    )
    endpoint.calls.update(n=0, probes=[], auth=[])

    local_app.post(f"{API}/settings/agent-models/refresh")

    # one models fetch plus one probe of the bootstrap candidate
    assert endpoint.calls["probes"] == ["llama3"]
    assert endpoint.calls["auth"] == ["Bearer sk-probe"] * 2


def test_bootstrap_with_a_succeeding_probe_enables_the_candidate(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    calls = endpoint.calls

    res = env_app.post(f"{API}/settings/agent-models/refresh")

    models = _by_id(res.json())
    assert models["llama3"]["enabled"] is True
    assert models["llama3"]["probe_status"] == "ok"
    assert models["llama3"]["probe_checked_at"] is not None
    assert models["mistral"]["enabled"] is False
    assert models["mistral"]["probe_status"] is None
    assert res.json()["bootstrap_refusal"] is None
    assert calls["probes"] == ["llama3"]


def test_bootstrap_also_enables_the_tier_mapped_models_the_endpoint_lists(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}, {"id": "qwen"}]
    settings_override(agent={"model_tiers": {"standard": "mistral", "fast": "gone"}})

    res = env_app.post(f"{API}/settings/agent-models/refresh")

    models = _by_id(res.json())
    assert models["llama3"]["enabled"] is True
    assert models["mistral"]["enabled"] is True
    assert models["mistral"]["probe_status"] == "ok"
    assert models["qwen"]["enabled"] is False
    assert "gone" not in models


def test_bootstrap_probes_every_model_before_its_first_write(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    endpoint.probes = {"llama3": "model llama3 is not available to this key"}
    settings_override(agent={"model_tiers": {"standard": "mistral"}})
    probes_at_flush: list[int] = []

    def record(*_: object) -> None:
        probes_at_flush.append(len(endpoint.calls["probes"]))

    event.listen(Session, "after_flush", record)
    try:
        env_app.post(f"{API}/settings/agent-models/refresh")
    finally:
        event.remove(Session, "after_flush", record)

    assert endpoint.calls["probes"] == ["llama3", "mistral"]
    assert probes_at_flush
    assert all(n == 2 for n in probes_at_flush)


def test_bootstrap_with_a_refused_probe_enables_nothing_and_shows_the_refusal(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    endpoint.probes = {"llama3": "model llama3 is not available to this key"}
    calls = endpoint.calls

    res = env_app.post(f"{API}/settings/agent-models/refresh")

    body = res.json()
    models = _by_id(body)
    assert not any(m["enabled"] for m in models.values())
    assert body["bootstrap_refusal"]["message"] == (
        "model llama3 is not available to this key"
    )
    assert body["bootstrap_refusal"]["checked_at"] is not None
    assert calls["probes"] == ["llama3"]

    # A plain read reports the stored refusal and probes nothing...
    plain = env_app.get(f"{API}/settings/agent-models").json()
    assert plain["bootstrap_refusal"]["message"] == body["bootstrap_refusal"]["message"]
    assert calls["probes"] == ["llama3"]
    # ...and the next refresh retries the bootstrap probe.
    env_app.post(f"{API}/settings/agent-models/refresh")
    assert calls["probes"] == ["llama3", "llama3"]


def test_bootstrap_refusal_shows_the_providers_sentence_from_a_json_body(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    endpoint.probes = {
        "llama3": '{"error": {"message": "no access to llama3", "code": 1}}'
    }

    body = env_app.post(f"{API}/settings/agent-models/refresh").json()

    assert body["bootstrap_refusal"]["message"] == "no access to llama3"


def test_enabling_into_a_non_empty_table_does_not_probe(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    calls = endpoint.calls
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3
    assert calls["probes"] == ["llama3"]

    res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    assert res.status_code == 200, res.text
    assert _by_id(res.json())["mistral"]["probe_status"] is None
    assert calls["probes"] == ["llama3"]


def test_enabling_into_an_empty_table_probes_the_row(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    endpoint.probes = {"llama3": "refused"}
    calls = endpoint.calls
    env_app.post(
        f"{API}/settings/agent-models/refresh"
    )  # bootstrap refused, table empty
    calls["probes"].clear()

    res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    assert res.status_code == 200, res.text
    mistral = _by_id(res.json())["mistral"]
    assert mistral["enabled"] is True
    assert mistral["probe_status"] == "ok"
    assert calls["probes"] == ["mistral"]


def test_an_unlisted_id_can_be_added_and_is_marked_unlisted(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    """An id the endpoint does not list is enabled anyway (a proxy's `/models`
    is no authority on what it serves) and shown as unavailable."""
    endpoint.models = [{"id": "llama3"}]
    calls = endpoint.calls
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3
    calls["probes"].clear()

    add_res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "hidden-model", "enabled": True}
    )
    assert add_res.status_code == 200, add_res.text
    added = _by_id(add_res.json())["hidden-model"]
    assert added["enabled"] is True
    listed = _by_id(env_app.post(f"{API}/settings/agent-models/refresh").json())
    assert listed["hidden-model"]["available"] is False


@pytest.mark.parametrize("budgets", [True, False])
def test_each_model_says_whether_a_price_is_entered(
    env_app: TestClient, endpoint: FakeEndpoint, *, budgets: bool
) -> None:
    """A price of 0 counts, allowed or not, and budgets on or off alike."""
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}, {"id": "qwen"}]
    zero = {"input": 0, "output": 0}
    settings_override(
        billing={"enabled": budgets, "llm_prices": {"llama3": zero, "qwen": zero}}
    )

    res = env_app.post(f"{API}/settings/agent-models/refresh")  # enables llama3

    listed = _by_id(res.json())
    assert [(m["enabled"], m["priced"]) for m in listed.values()] == [
        (True, True),
        (False, False),
        (False, True),
    ]


def test_a_changed_price_shows_in_the_next_read(env_app: TestClient) -> None:
    env_app.patch(
        f"{API}/settings/agent-models", json={"id": "llama3", "enabled": True}
    )
    read = f"{API}/settings/agent-models"
    assert _by_id(env_app.get(read).json())["llama3"]["priced"] is False

    settings_override(billing={"llm_prices": {"llama3": {"input": 1, "output": 2}}})

    assert _by_id(env_app.get(read).json())["llama3"]["priced"] is True


def test_bootstrap_losing_a_race_to_a_competing_insert_is_ignored(
    env_app: TestClient, monkeypatch: pytest.MonkeyPatch, endpoint: FakeEndpoint
) -> None:
    """The same id inserted by a rival between the empty-table check and the
    commit trips the primary key; the loser swallows it and the winner's row
    survives."""
    endpoint.models = [{"id": "llama3"}]
    real_probe = catalogue.probe_model

    def probe_then_lose_race(connection, model_id):
        result = real_probe(connection, model_id)
        with new_session() as rival:
            rival.add(AgentModel(id="llama3"))
            rival.commit()
        return result

    monkeypatch.setattr(catalogue, "probe_model", probe_then_lose_race)

    res = env_app.post(f"{API}/settings/agent-models/refresh")

    assert res.status_code == 200, res.text
    with new_session() as db:
        assert [m.id for m in db.query(AgentModel)] == ["llama3"]


def test_refresh_reprobes_the_fallback_model_only(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3
    env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    endpoint.calls.update(n=0, probes=[], auth=[])
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    endpoint.probes = {"llama3": "key revoked"}
    calls = endpoint.calls
    res = env_app.post(f"{API}/settings/agent-models/refresh")

    assert calls["probes"] == ["llama3"]
    models = _by_id(res.json())
    assert models["llama3"]["probe_status"] == "refused"
    assert models["llama3"]["probe_message"] == "key revoked"
    assert models["mistral"]["probe_status"] is None


def test_base_url_change_wipe_clears_a_stored_refusal_so_the_probe_reruns(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    endpoint.probes = {"llama3": "no access"}
    local_app.put(f"{API}/settings/agent-llm", json={"base_url": endpoint.url})
    refused = local_app.post(f"{API}/settings/agent-models/refresh").json()
    assert refused["bootstrap_refusal"]["message"] == "no access"

    endpoint.calls.update(n=0, probes=[], auth=[])
    endpoint.models = [{"id": "gpt-x"}]
    endpoint.probes = {}
    calls = endpoint.calls
    put_res = local_app.put(
        f"{API}/settings/agent-llm", json={"base_url": endpoint.other_url}
    )
    assert put_res.status_code == 200, put_res.text
    # The save's sync re-bootstraps the wiped table with the one probe.
    assert calls["probes"] == ["gpt-x"]

    body = local_app.get(f"{API}/settings/agent-models").json()
    assert body["bootstrap_refusal"] is None
    models = _by_id(body)
    assert models["gpt-x"]["probe_status"] == "ok"


def test_no_connection_lists_no_models(local_app: TestClient) -> None:
    res = local_app.post(f"{API}/settings/agent-models/refresh")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["models"] == []
    assert body["error"] is None


# --- the network is touched by a save and a refresh only -------------------


def test_only_a_save_and_a_refresh_fetch_and_probe(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    calls = endpoint.calls
    with new_session() as db:
        seed_agent_models(db, "llama3")

    for path in ("/version/", "/settings/agent-llm", "/settings/agent-models"):
        assert env_app.get(f"{API}{path}").status_code == 200
    env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )
    env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": False}
    )
    assert calls["n"] == 0
    assert calls["probes"] == []

    put = env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})
    assert put.status_code == 200, put.text
    assert calls["n"] == 1
    assert calls["probes"] == ["llama3"]

    env_app.post(f"{API}/settings/agent-models/refresh")
    assert calls["n"] == 2
    assert calls["probes"] == ["llama3", "llama3"]

    env_app.get(f"{API}/version/")
    env_app.get(f"{API}/settings/agent-models")
    assert calls["n"] == 2


def test_a_plain_read_lists_the_curated_rows_without_the_endpoint(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    calls = endpoint.calls
    with new_session() as db:
        seed_agent_models(db, "beta", "alpha")

    body = env_app.get(f"{API}/settings/agent-models").json()

    assert [m["id"] for m in body["models"]] == ["alpha", "beta"]
    assert all(m["available"] is True for m in body["models"])
    assert all(m["context_length"] is None for m in body["models"])
    assert body["error"] is None
    assert calls["n"] == 0


def test_a_plain_read_reports_the_refusal_while_the_table_is_empty(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    endpoint.probes = {"llama3": "no access"}
    env_app.post(f"{API}/settings/agent-models/refresh")

    body = env_app.get(f"{API}/settings/agent-models").json()

    assert body["models"] == []
    assert body["bootstrap_refusal"]["message"] == "no access"


def test_a_save_retries_a_refused_bootstrap(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    endpoint.probes = {"llama3": "no access"}
    refused = env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-a"})
    assert refused.status_code == 200, refused.text
    shown = env_app.get(f"{API}/settings/agent-models").json()
    assert shown["bootstrap_refusal"]["message"] == "no access"

    endpoint.calls.update(n=0, probes=[], auth=[])
    endpoint.models = [{"id": "llama3"}]
    endpoint.probes = {}
    calls = endpoint.calls
    env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-a"})

    assert calls["probes"] == ["llama3"]
    body = env_app.get(f"{API}/settings/agent-models").json()
    assert body["bootstrap_refusal"] is None


def test_refresh_without_a_connection_is_the_empty_view(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    calls = endpoint.calls

    body = local_app.post(f"{API}/settings/agent-models/refresh").json()

    assert body == {"models": [], "bootstrap_refusal": None, "error": None}
    assert calls["n"] == 0


# --- curation PATCH ----------------------------------------------------------


def test_enable_and_disable_via_patch(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3

    enable_res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )
    enabled = _by_id(enable_res.json())
    assert enabled["mistral"]["enabled"] is True

    disable_res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "llama3", "enabled": False}
    )
    assert "llama3" not in _by_id(disable_res.json())


def test_disabling_a_tier_mapped_model_is_422(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3
    with new_session() as db:
        runtime_settings.write(
            db, {"agent.model_tiers": {"fast": "llama3"}}, actor="test"
        )

    res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "llama3", "enabled": False}
    )

    assert res.status_code == 422, res.text
    assert "Remap tier fast" in res.json()["detail"]


# --- base URL change, availability, failed fetch ----------------------------


def test_base_url_change_clears_models_then_rebootstraps(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    local_app.put(f"{API}/settings/agent-llm", json={"base_url": endpoint.url})
    local_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3

    endpoint.calls.update(n=0, probes=[], auth=[])
    endpoint.models = [{"id": "gpt-x"}, {"id": "gpt-y"}]
    endpoint.probes = {}
    calls = endpoint.calls
    put_res = local_app.put(
        f"{API}/settings/agent-llm", json={"base_url": endpoint.other_url}
    )
    assert put_res.status_code == 200, put_res.text

    # The save's sync re-bootstraps the wiped table with the one probe.
    assert calls["probes"] == ["gpt-x"]

    res = local_app.post(f"{API}/settings/agent-models/refresh")
    models = _by_id(res.json())
    assert "llama3" not in models
    assert models["gpt-x"]["enabled"] is True
    assert models["gpt-x"]["probe_status"] == "ok"
    assert models["gpt-y"]["enabled"] is False


def test_base_url_change_is_a_single_commit(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch, endpoint: FakeEndpoint
) -> None:
    """The setting write and the curated-model wipe land in one commit, so a
    failure between them (a crash, a lost connection) cannot save the new
    URL while leaving the old provider's rows in place."""
    endpoint.models = [{"id": "llama3"}]
    local_app.put(f"{API}/settings/agent-llm", json={"base_url": endpoint.url})
    local_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3

    from sqlalchemy.orm import Session as OrmSession

    commits = {"n": 0}
    original_commit = OrmSession.commit

    def counting_commit(self: OrmSession) -> None:
        commits["n"] += 1
        original_commit(self)

    monkeypatch.setattr(OrmSession, "commit", counting_commit)
    with new_session() as db:
        llm.save_connection(db, {"base_url": endpoint.other_url}, actor="test")

    assert commits["n"] == 1


def test_refresh_marks_a_vanished_enabled_model_unavailable(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}, {"id": "mistral"}]
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3
    env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    endpoint.calls.update(n=0, probes=[], auth=[])
    endpoint.models = [{"id": "llama3"}]
    endpoint.probes = {}
    res = env_app.post(f"{API}/settings/agent-models/refresh")

    models = _by_id(res.json())
    assert models["mistral"]["available"] is False
    assert models["mistral"]["enabled"] is True

    disable_res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": False}
    )
    assert disable_res.status_code == 200, disable_res.text
    assert "mistral" not in _by_id(disable_res.json())


def test_failed_fetch_reports_error_and_keeps_enabled_models_available(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = [{"id": "llama3"}]
    env_app.post(f"{API}/settings/agent-models/refresh")  # bootstraps llama3

    endpoint.models_status = 500
    res = env_app.post(f"{API}/settings/agent-models/refresh")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["error"] is not None
    assert "Could not list models from the endpoint" in body["error"]
    models = _by_id(body)
    assert models["llama3"]["available"] is True


def test_live_edit_enabling_verification_without_smtp_is_422(app: FastAPI, db) -> None:
    authenticate_as(app, add_user(db, role=UserRole.ADMIN))
    client = TestClient(app)
    url = f"{API}/settings/instance"
    for name, value in (
        ("auth.registration_verify_email", False),
        ("auth.registration_enabled", True),
    ):
        assert client.put(f"{url}/{name}", json={"value": value}).status_code == 200

    res = client.put(f"{url}/auth.registration_verify_email", json={"value": True})

    assert res.status_code == 422
    assert "SMTP_HOST" in res.json()["detail"]
    stored = {r.key: r.value for r in db.query(RuntimeSetting).all()}
    assert stored["auth.registration_verify_email"] == "false"


def test_unrelated_live_edit_is_not_refused_over_missing_smtp(app: FastAPI, db) -> None:
    authenticate_as(app, add_user(db, role=UserRole.ADMIN))
    client = TestClient(app)
    url = f"{API}/settings/instance"
    db.add(RuntimeSetting(key="auth.registration_enabled", value="true"))
    db.commit()

    res = client.put(f"{url}/runs.worker_runs", json={"value": 5})

    assert res.status_code == 200


@pytest.mark.parametrize(
    ("field", "limit"), [("api_key", 4096), ("base_url", 2048)], ids=["key", "url"]
)
def test_a_connection_value_over_its_limit_is_422(
    local_app: TestClient, endpoint: FakeEndpoint, field: str, limit: int
) -> None:
    head = f"{endpoint.url}/" if field == "base_url" else "sk-"
    value = head + "k" * (limit - len(head))
    url = f"{API}/settings/agent-llm"

    assert local_app.put(url, json={field: value}).status_code == 200
    assert local_app.put(url, json={field: value + "k"}).status_code == 422
    assert local_app.post(f"{url}/test", json={field: value + "k"}).status_code == 422


@pytest.mark.parametrize(("length", "status"), [(512, 200), (513, 422)])
def test_a_model_id_takes_at_most_512_characters(
    env_app: TestClient, length: int, status: int
) -> None:
    res = env_app.patch(
        f"{API}/settings/agent-models", json={"id": "m" * length, "enabled": True}
    )

    assert res.status_code == status, res.text
