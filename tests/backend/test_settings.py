"""Settings validation: auth, workers, execution, OIDC, telemetry and feedback."""

import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pypsa_app.backend import infrastructure
from pypsa_app.backend.boot import check_server_infrastructure
from pypsa_app.backend.settings import (
    FEEDBACK_SINK_LOCAL_DEFAULT,
    FIELDS,
    Settings,
    explicit,
    registration_verification_problem,
)
from pypsa_app.backend.settings.renamed import RENAMED_ENV
from tests.support.settings import BUCKET_ENV, BUCKET_SETTINGS, merged

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def _auth_kwargs(**overrides: Any) -> dict[str, Any]:
    """A fully valid auth-enabled configuration, with per-test overrides."""
    base = {
        "mode": "server",
        "infra": {"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
    }
    return merged(BUCKET_SETTINGS, base, overrides)


def _server_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment of a valid server-mode deployment."""
    monkeypatch.setenv("PYPSA_APP_MODE", "server")
    for name, value in BUCKET_ENV.items():
        monkeypatch.setenv(name, value)


# --- Environment names ----------------------------------------------------


@pytest.mark.parametrize(
    ("env", "value", "read", "expected"),
    [
        ("RUNS_MAX_QUEUE_AGE", "123", lambda s: s.runs.max_queue_age, 123),
        (
            "STORE_BUCKET_ACCESS_KEY_ID",
            "AKIAEXAMPLE",
            lambda s: s.store.bucket_access_key_id,
            "AKIAEXAMPLE",
        ),
        ("AGENT_LLM_API_KEY", "sk-1", lambda s: s.agent.llm_api_key, "sk-1"),
        (
            "INFRA_DB_RESET_ON_DRIFT",
            "true",
            lambda s: s.infra.db_reset_on_drift,
            True,
        ),
        (
            "BILLING_DEFAULT_MONTHLY_CREDIT",
            "12.5",
            lambda s: s.billing.default_monthly_credit,
            12.5,
        ),
        (
            "NETWORKS_MAX_UPLOAD_SIZE_MB",
            "7",
            lambda s: s.networks.max_upload_size_mb,
            7,
        ),
        (
            "APP_MAP_STYLE_URL_DARK",
            "https://tiles.example/dark",
            lambda s: s.app.map_style_url_dark,
            "https://tiles.example/dark",
        ),
    ],
)
def test_env_variable_lands_in_its_domain(
    monkeypatch: pytest.MonkeyPatch, env: str, value: str, read: Any, expected: Any
) -> None:
    _server_env(monkeypatch)
    monkeypatch.setenv(f"PYPSA_APP_{env}", value)
    assert read(Settings()) == expected


def test_oidc_env_variables_land_in_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    _server_env(monkeypatch)
    monkeypatch.setenv("PYPSA_APP_AUTH_OIDC_ISSUER_URL", "https://issuer.example")
    monkeypatch.setenv("PYPSA_APP_AUTH_OIDC_CLIENT_ID", "client")
    monkeypatch.setenv("PYPSA_APP_AUTH_OIDC_CLIENT_SECRET", "secret")
    s = Settings()
    assert s.auth.oidc_client_id == "client"
    assert s.oidc_enabled is True


def test_mode_is_a_root_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    _server_env(monkeypatch)
    assert Settings().mode == "server"


def test_an_old_bare_name_is_refused_naming_its_new_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODE", "server")
    monkeypatch.setenv("OIDC_ONLY", "true")
    with pytest.raises(
        ValidationError,
        match="MODE -> PYPSA_APP_MODE, OIDC_ONLY -> PYPSA_APP_AUTH_OIDC_ONLY",
    ):
        Settings()


def test_an_old_name_in_the_dotenv_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("RUN_SYNC_INTERVAL=5\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(
        ValidationError, match="RUN_SYNC_INTERVAL -> PYPSA_APP_RUNS_SYNC_INTERVAL"
    ):
        Settings(_env_file=".env")


def test_the_retired_store_upstream_is_refused_naming_upstream_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STORE_UPSTREAM", "https://upstream.example")
    with pytest.raises(ValidationError, match="PYPSA_APP_APP_UPSTREAM_URL"):
        Settings()


@pytest.mark.parametrize(
    "name", ["APP_PORT", "FILE_HOST_PORT", "EXEC_RUNTIME", "EXEC_HOST_SECRET"]
)
def test_compose_shared_names_and_empty_old_names_boot(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "8000")
    monkeypatch.setenv("SENTRY_DSN", "")
    assert Settings().mode == "local"


def test_every_renamed_env_name_points_at_a_field() -> None:
    assert set(RENAMED_ENV.values()) <= set(FIELDS)


def test_an_out_of_scope_variable_is_refused_naming_the_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYPSA_APP_RUNS_SYNC_INTERVAL", "30")
    with pytest.raises(
        ValidationError,
        match="PYPSA_APP_RUNS_SYNC_INTERVAL is a server-mode setting and "
        "PYPSA_APP_MODE=local",
    ):
        Settings()


def test_server_mode_names_the_missing_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_env(monkeypatch)
    monkeypatch.delenv("PYPSA_APP_APP_BASE_URL")
    with pytest.raises(
        ValidationError,
        match="PYPSA_APP_APP_BASE_URL is required in PYPSA_APP_MODE=server",
    ):
        Settings()


def test_derived_values_are_not_explicit() -> None:
    s = Settings(app={"port": 8123})
    assert s.store.file_host_port == 8124
    assert s.infra.database_url.startswith("sqlite:///")
    assert "app.port" in explicit(s)
    assert "store.file_host_port" not in explicit(s)
    assert "infra.database_url" not in explicit(s)


def test_server_default_file_host_port_is_not_explicit() -> None:
    s = Settings(**_auth_kwargs())
    assert s.store.file_host_port == 8001
    assert "store.file_host_port" not in explicit(s)


# --- Auth ---------------------------------------------------------------


def test_defaults_keep_auth_and_registration_disabled() -> None:
    s = Settings()
    assert s.auth_enabled is False
    assert s.auth.registration_enabled is False


def test_auth_enabled_with_full_stack_is_accepted() -> None:
    s = Settings(**_auth_kwargs())
    assert s.auth_enabled is True


def test_server_mode_with_sqlite_constructs() -> None:
    s = Settings(**_auth_kwargs(infra={"database_url": "sqlite:////tmp/x.db"}))
    assert s.auth_enabled is True


def test_server_infrastructure_accepts_the_full_stack() -> None:
    check_server_infrastructure(Settings(**_auth_kwargs()))


def test_server_infrastructure_is_a_no_op_in_local_mode() -> None:
    check_server_infrastructure(Settings())


def test_server_infrastructure_rejects_sqlite() -> None:
    settings = Settings(**_auth_kwargs(infra={"database_url": "sqlite:////tmp/x.db"}))
    with pytest.raises(RuntimeError, match="postgresql"):
        check_server_infrastructure(settings)


def test_server_infrastructure_requires_redis() -> None:
    settings = Settings(**_auth_kwargs(infra={"redis_url": None}))
    with pytest.raises(
        RuntimeError,
        match="PYPSA_APP_INFRA_REDIS_URL is required for PYPSA_APP_MODE=server",
    ):
        check_server_infrastructure(settings)


def test_registration_without_auth_raises() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_REGISTRATION_ENABLED"):
        Settings(auth={"registration_enabled": True})


def test_registration_with_auth_is_accepted() -> None:
    s = Settings(
        **_auth_kwargs(auth={"registration_enabled": True, "smtp_host": "mail"})
    )
    assert s.auth.registration_enabled is True
    assert registration_verification_problem(s) is None


def test_registration_with_verification_needs_smtp() -> None:
    # Builds, since a stored override may still supply SMTP.
    s = Settings(**_auth_kwargs(auth={"registration_enabled": True}))

    problem = registration_verification_problem(s)

    assert problem is not None
    assert "PYPSA_APP_AUTH_SMTP_HOST" in problem
    assert "PYPSA_APP_AUTH_REGISTRATION_VERIFY_EMAIL" in problem
    assert "PYPSA_APP_AUTH_REGISTRATION_ENABLED" in problem


def test_registration_without_verification_needs_no_smtp() -> None:
    s = Settings(
        **_auth_kwargs(
            auth={"registration_enabled": True, "registration_verify_email": False}
        )
    )
    assert s.smtp_enabled is False
    assert registration_verification_problem(s) is None


def test_verification_default_is_harmless_with_registration_off() -> None:
    s = Settings(**_auth_kwargs())
    assert s.auth.registration_verify_email is True
    assert registration_verification_problem(s) is None


def test_local_mode_ignores_the_verification_guard() -> None:
    s = Settings()
    assert s.auth.registration_verify_email is True
    assert registration_verification_problem(s) is None


def test_worker_defaults() -> None:
    s = Settings()
    assert s.worker_kind_set == {"run", "task", "turn", "io"}
    assert s.worker_caps == {"run": 2, "task": 2, "turn": 4, "io": 8}


def test_worker_kinds_parse_a_subset() -> None:
    s = Settings(runs={"worker_kinds": " task , io "})
    assert s.worker_kind_set == {"task", "io"}


@pytest.mark.parametrize("kinds", ["run", "task", "run,task,turn"])
def test_worker_kinds_with_backend_access_must_include_io(kinds: str) -> None:
    with pytest.raises(ValidationError, match=r"PYPSA_APP_RUNS_WORKER_KINDS.*io"):
        Settings(runs={"worker_kinds": kinds})


def test_worker_io_zero_is_rejected_with_backend_access() -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_RUNS_WORKER_IO"):
        Settings(runs={"worker_io": 0})


def test_worker_io_zero_is_accepted_on_a_turns_only_worker() -> None:
    s = Settings(runs={"worker_kinds": "turn,io", "worker_io": 0})
    assert s.worker_caps["io"] == 0


def test_turns_only_worker_needs_no_io() -> None:
    s = Settings(runs={"worker_kinds": "turn"})
    assert s.worker_kind_set == {"turn"}


@pytest.mark.parametrize("kinds", ["bogus", "run,bogus", "", "settle", "delivery"])
def test_worker_kinds_reject_unknown_or_empty(kinds: str) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_RUNS_WORKER_KINDS"):
        Settings(runs={"worker_kinds": kinds})


def test_worker_runs_zero_is_accepted() -> None:
    s = Settings(runs={"worker_runs": 0})
    assert s.worker_caps == {"run": 0, "task": 2, "turn": 4, "io": 8}


def test_worker_caps_reject_negative_and_non_integer() -> None:
    with pytest.raises(ValidationError):
        Settings(runs={"worker_tasks": -1})
    with pytest.raises(ValidationError):
        Settings(runs={"worker_runs": "many"})


# --- Exec runtime ---------------------------------------------------------

EXEC_HOST = {"exec_host_url": "http://exec-host:8000", "exec_host_secret": "s" * 16}


def _exec(runtime: str, **host: str) -> dict[str, Any]:
    return _auth_kwargs(runs={"exec_runtime": runtime, **host})


def test_exec_runtime_defaults_to_disabled() -> None:
    s = Settings()
    assert s.runs.exec_runtime == "disabled"
    assert s.exec_active is True


def test_exec_runtime_rejects_unknown_literal() -> None:
    with pytest.raises(ValidationError):
        Settings(**_exec("gvisor", **EXEC_HOST))


def test_resolved_exec_runtime_pins_local_mode_to_unsafe_process() -> None:
    s = Settings()
    assert s.is_local is True
    assert s.runs.exec_runtime == "disabled"
    assert s.resolved_exec_runtime == "unsafe-process"


def test_resolved_exec_runtime_uses_exec_runtime_in_server_mode() -> None:
    s = Settings(**_exec("microvm", **EXEC_HOST))
    assert s.resolved_exec_runtime == "microvm"
    assert s.exec_active is True


def test_resolved_exec_runtime_server_mode_defaults_to_disabled() -> None:
    s = Settings(**_auth_kwargs())
    assert s.resolved_exec_runtime == "disabled"
    assert s.exec_active is False


@pytest.mark.parametrize("runtime", ["unsafe-process", "microvm"])
def test_server_exec_runtime_without_exec_host_url_raises(runtime: str) -> None:
    settings = Settings(**_exec(runtime))
    with pytest.raises(RuntimeError, match="PYPSA_APP_RUNS_EXEC_HOST_URL"):
        check_server_infrastructure(settings)


def test_server_exec_runtime_without_exec_host_secret_raises() -> None:
    settings = Settings(
        **_exec("unsafe-process", exec_host_url="http://exec-host:8000")
    )
    with pytest.raises(RuntimeError, match="PYPSA_APP_RUNS_EXEC_HOST_SECRET"):
        check_server_infrastructure(settings)


def test_server_exec_host_url_alone_requires_the_secret() -> None:
    """A set URL needs its secret even when runs and the assistant are off."""
    settings = Settings(**_exec("disabled", exec_host_url="http://exec-host:8000"))
    with pytest.raises(RuntimeError, match="PYPSA_APP_RUNS_EXEC_HOST_SECRET"):
        check_server_infrastructure(settings)


def test_server_exec_runtime_with_exec_host_is_accepted() -> None:
    s = Settings(**_exec("unsafe-process", **EXEC_HOST))
    assert s.runs.exec_runtime == "unsafe-process"
    assert s.runs.exec_host_url == "http://exec-host:8000"


def test_local_mode_rejects_an_explicit_exec_runtime() -> None:
    with pytest.raises(
        ValueError, match=r"PYPSA_APP_RUNS_EXEC_RUNTIME.*PYPSA_APP_MODE=local"
    ):
        Settings(runs={"exec_runtime": "unsafe-process"})


# --- OIDC ---------------------------------------------------------------


def test_oidc_disabled_by_default() -> None:
    s = Settings()
    assert s.oidc_enabled is False


def test_partial_oidc_config_raises() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ISSUER_URL"):
        Settings(**_auth_kwargs(auth={"oidc_issuer_url": "https://issuer.example"}))


def test_partial_oidc_config_missing_secret_raises() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ISSUER_URL"):
        Settings(
            **_auth_kwargs(
                auth={
                    "oidc_issuer_url": "https://issuer.example",
                    "oidc_client_id": "client",
                }
            )
        )


def test_oidc_only_without_oidc_raises() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ONLY"):
        Settings(**_auth_kwargs(auth={"oidc_only": True}))


FULL_OIDC = {
    "oidc_issuer_url": "https://issuer.example",
    "oidc_client_id": "client",
    "oidc_client_secret": "secret",
}


def test_full_oidc_config_is_accepted_and_enabled() -> None:
    s = Settings(**_auth_kwargs(auth=FULL_OIDC))
    assert s.oidc_enabled is True


def test_oidc_only_with_full_oidc_config_is_accepted() -> None:
    s = Settings(**_auth_kwargs(auth={**FULL_OIDC, "oidc_only": True}))
    assert s.auth.oidc_only is True


def test_oidc_fields_are_server_only() -> None:
    with pytest.raises(ValueError, match="server-mode setting"):
        Settings(
            auth={
                **FULL_OIDC,
                "oidc_provider_name": "Acme SSO",
                "oidc_jit_enabled": False,
                "oidc_only": True,
                "oidc_initial_admin": "admin@example.com",
            }
        )


def test_worker_kinds_accept_the_in_loop_kinds() -> None:
    s = Settings(runs={"worker_kinds": "turn,task,io", "worker_turns": 0})
    assert s.worker_kind_set == {"turn", "task", "io"}
    assert s.worker_caps["turn"] == 0


def test_worker_kinds_reject_the_retired_cell_run_kind() -> None:
    with pytest.raises(ValidationError):
        Settings(runs={"worker_kinds": "run,cell_run,io"})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" example.com , hooks.myorg.dev ,,", ["example.com", "hooks.myorg.dev"]),
        ("", []),
        ("Example.com, HOOKS.MyOrg.dev", ["example.com", "hooks.myorg.dev"]),
    ],
)
def test_resolved_callback_domains(raw: str, expected: list[str]) -> None:
    s = Settings(**_auth_kwargs(runs={"callback_url_allowed_domains": raw}))
    assert s.resolved_callback_domains == expected


def test_telemetry_level_defaults_to_off_and_needs_no_salt() -> None:
    assert Settings().infra.telemetry_level == "off"


@pytest.mark.parametrize("level", ["metadata", "content"])
@pytest.mark.parametrize("salt", [None, ""])
def test_a_telemetry_level_without_a_salt_is_rejected(
    level: str, salt: str | None
) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_INFRA_TELEMETRY_SALT"):
        Settings(infra={"telemetry_level": level, "telemetry_salt": salt})


def test_a_telemetry_level_with_a_salt_is_accepted() -> None:
    s = Settings(infra={"telemetry_level": "metadata", "telemetry_salt": "x"})
    assert s.infra.telemetry_salt.get_secret_value() == "x"


def test_feedback_sink_defaults_to_the_public_feedback_endpoint_in_local_mode() -> None:
    s = Settings(mode="local")
    assert s.infra.feedback_sink == "https://feedback.pypsa.org/api/feedback"
    assert s.feedback_enabled is True
    assert "infra.feedback_sink" not in explicit(s)


def test_feedback_sink_has_no_default_in_server_mode() -> None:
    s = Settings(**_auth_kwargs())
    assert s.infra.feedback_sink is None
    assert s.feedback_enabled is False


@pytest.mark.parametrize(
    "sink", ["https://console.example/api/feedback", "http://127.0.0.1:9/api/feedback"]
)
def test_feedback_sink_accepts_https_or_loopback_http(sink: str) -> None:
    s = Settings(mode="local", infra={"feedback_sink": sink})
    assert s.infra.feedback_sink == sink


@pytest.mark.parametrize(
    "sink", ["http://console.example/api/feedback", "console.example/api/feedback"]
)
def test_feedback_sink_refuses_cleartext_remote(sink: str) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_INFRA_FEEDBACK_SINK"):
        Settings(mode="local", infra={"feedback_sink": sink})


def test_empty_feedback_sink_turns_feedback_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYPSA_APP_INFRA_FEEDBACK_SINK", "")
    assert Settings(mode="local").feedback_enabled is False


def test_empty_feedback_sink_in_dotenv_turns_feedback_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PYPSA_APP_INFRA_FEEDBACK_SINK", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("PYPSA_APP_INFRA_FEEDBACK_SINK=\n")
    s = Settings(mode="local", _env_file=env_file)  # type: ignore[call-arg]
    assert s.feedback_enabled is False


def test_feedback_sink_env_overrides_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PYPSA_APP_INFRA_FEEDBACK_SINK=https://console.example/api/feedback\n"
    )
    monkeypatch.setenv("PYPSA_APP_INFRA_FEEDBACK_SINK", "")
    s = Settings(mode="local", _env_file=env_file)  # type: ignore[call-arg]
    assert s.feedback_enabled is False
    monkeypatch.delenv("PYPSA_APP_INFRA_FEEDBACK_SINK")
    s = Settings(mode="local", _env_file=env_file)  # type: ignore[call-arg]
    assert s.infra.feedback_sink == "https://console.example/api/feedback"


def test_feedback_pseudonymized_only_in_server_mode() -> None:
    assert Settings(**_auth_kwargs()).feedback_pseudonymized is True
    assert Settings(mode="local").feedback_pseudonymized is False


def test_feedback_sink_bearer_is_none_without_token_or_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)
    assert Settings().feedback_sink_bearer is None


def test_explicit_sink_never_gets_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The OTLP bearer is for the collector, whatever sink is configured."""
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_HEADERS", "X-Other=1,Authorization=Bearer%20abc123"
    )
    monkeypatch.setenv(
        "PYPSA_APP_INFRA_FEEDBACK_SINK", "https://console.example/api/feedback"
    )
    assert Settings().feedback_sink_bearer is None


def test_feedback_sink_bearer_is_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)
    s = Settings(infra={"feedback_sink_token": "tok"})
    assert s.feedback_sink_bearer == "tok"


def test_default_sink_never_gets_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The OTLP bearer is for the user's collector, not the public feedback endpoint."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20abc123")
    monkeypatch.delenv("PYPSA_APP_INFRA_FEEDBACK_SINK", raising=False)
    local = Settings(mode="local")
    assert local.infra.feedback_sink == FEEDBACK_SINK_LOCAL_DEFAULT
    assert local.feedback_sink_bearer is None


def test_feedback_sink_token_wins_over_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20abc123")
    s = Settings(infra={"feedback_sink_token": "tok"})
    assert s.feedback_sink_bearer == "tok"


SINK = "https://console.example/api/feedback"


def _fallback_warnings(
    caplog: pytest.LogCaptureFixture, settings: Settings
) -> list[str]:
    with caplog.at_level(logging.WARNING, logger=infrastructure.__name__):
        infrastructure.warn_dropped_feedback_bearer_fallback(settings)
    return [r.getMessage() for r in caplog.records]


def test_dropped_fallback_warns_for_explicit_sink_with_otlp_bearer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20collector-secret"
    )
    monkeypatch.setenv("PYPSA_APP_INFRA_FEEDBACK_SINK", SINK)
    (message,) = _fallback_warnings(caplog, Settings(mode="local"))
    assert "PYPSA_APP_INFRA_FEEDBACK_SINK_TOKEN" in message
    assert "collector-secret" not in message


@pytest.mark.parametrize(
    ("header", "sink", "token"),
    [
        ("Authorization=Bearer%20collector-secret", SINK, "tok"),
        ("Authorization=Bearer%20collector-secret", None, None),
        (None, SINK, None),
        ("Authorization=Basic%20abc", SINK, None),
        ("Authorization=Bearer%20collector-secret", "", None),
    ],
    ids=["token-set", "default-sink", "no-header", "basic-auth", "feedback-off"],
)
def test_dropped_fallback_stays_quiet(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    header: str | None,
    sink: str | None,
    token: str | None,
) -> None:
    for name, value in (
        ("OTEL_EXPORTER_OTLP_HEADERS", header),
        ("PYPSA_APP_INFRA_FEEDBACK_SINK", sink),
        ("PYPSA_APP_INFRA_FEEDBACK_SINK_TOKEN", token),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert _fallback_warnings(caplog, Settings(mode="local")) == []
