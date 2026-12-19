"""Every setting carries scope, editable, category and secret markers."""

import typing

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import (
    EDITABLE_CLASSES,
    FIELD_EDITABLE,
    FIELDS,
    SCOPES,
    meta,
)

BOOT = {
    "mode",
    "app.bind_host",
    "app.data_dir",
    "app.base_url",
    "app.port",
    "store.app_url",
    "store.file_host_url",
    "store.file_host_port",
    "store.file_host_keys",
    "infra.database_url",
    "infra.db_reset_on_drift",
    "infra.log_format",
    "infra.sentry_dsn",
    "infra.sentry_environment",
    "infra.telemetry_level",
    "infra.telemetry_salt",
    "infra.feedback_sink",
    "infra.feedback_sink_token",
    "infra.feedback_staff",
    "networks.record_cache_size",
}


def test_every_field_carries_an_editable_class() -> None:
    assert set(FIELD_EDITABLE) == set(FIELDS)
    assert set(FIELD_EDITABLE.values()) <= set(EDITABLE_CLASSES)


def test_every_field_carries_a_scope() -> None:
    assert {spec.scope for spec in FIELDS.values()} <= set(SCOPES)


def test_boot_fields_are_the_env_only_ones() -> None:
    assert {n for n, c in FIELD_EDITABLE.items() if c == "boot"} == BOOT


def test_oidc_only_and_trust_cloudflare_ip_are_live() -> None:
    assert FIELD_EDITABLE["auth.oidc_only"] == "live"
    assert FIELD_EDITABLE["infra.trust_cloudflare_ip"] == "live"


@pytest.mark.parametrize("marker", ["editable", "scope"])
@pytest.mark.parametrize("value", [None, "sometimes"])
def test_field_without_a_valid_marker_raises(
    monkeypatch: pytest.MonkeyPatch, marker: str, value: str | None
) -> None:
    info = FIELDS["auth.oidc_only"].info
    extra = dict(info.json_schema_extra or {})
    if value is None:
        extra.pop(marker)
    else:
        extra[marker] = value
    monkeypatch.setattr(info, "json_schema_extra", extra)
    with pytest.raises(RuntimeError, match=r"auth\.oidc_only"):
        meta._walk()


SECRETS = {
    "auth.oidc_client_secret",
    "auth.smtp_password",
    "store.bucket_secret_access_key",
    "store.file_host_keys",
    "runs.exec_host_secret",
    "agent.llm_api_key",
    "infra.telemetry_salt",
    "infra.feedback_sink_token",
}


def test_secret_marker_set_is_the_expected_ones() -> None:
    assert settings_module.FIELD_SECRETS == SECRETS
    assert "infra.sentry_dsn" not in settings_module.FIELD_SECRETS
    assert "store.bucket_access_key_id" not in settings_module.FIELD_SECRETS


def test_every_field_resolves_to_a_control() -> None:
    for name in FIELDS:
        control, options = settings_module.field_control(name)
        assert control in typing.get_args(settings_module.Control)
        assert (options is not None) == (control == "enumeration")
    control = settings_module.field_control
    assert control("mode") == ("enumeration", ("local", "server"))
    assert control("agent.llm_api_key")[0] == "secret"
    assert control("infra.telemetry_salt")[0] == "secret"
    assert control("app.cors_origins")[0] == "list"
    assert control("runs.worker_kinds")[0] == "list"
    assert control("runs.callback_url_allowed_domains")[0] == "list"
    assert control("agent.model_tiers")[0] == "json"
    assert control("store.exclude_patterns")[0] == "json"
    assert control("auth.oidc_only")[0] == "boolean"
    assert control("infra.sentry_dsn")[0] == "string"
    assert control("store.lazy_min_bytes")[0] == "integer"


def test_nullable_env_var_and_label() -> None:
    assert settings_module.field_nullable("agent.llm_api_key")
    assert settings_module.field_nullable("app.base_url")
    assert not settings_module.field_nullable("store.file_link_inline_ttl")
    assert (
        settings_module.env_var("agent.llm_base_url") == "PYPSA_APP_AGENT_LLM_BASE_URL"
    )
    assert settings_module.env_var("mode") == "PYPSA_APP_MODE"
    assert settings_module.field_label("agent.llm_base_url") == "LLM base URL"
    assert settings_module.field_label("auth.oidc_client_id") == "OIDC client ID"
    assert settings_module.field_label("store.app_url") == "Store URL"


def test_categories_follow_the_declared_order() -> None:
    assert settings_module.CATEGORY_ORDER == (
        "Application",
        "File host",
        "Observability",
        "Database",
        "Authentication",
        "Networks",
        "Worker",
        "Runs",
        "Execution",
        "Agent",
        "Redis",
        "Rate limiting",
        "Email",
        "Sharing",
        "Billing",
    )


def test_the_retired_subagent_models_setting_is_gone() -> None:
    assert "agent.subagent_models" not in FIELDS
