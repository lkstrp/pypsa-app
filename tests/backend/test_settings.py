"""Auth-related settings validation."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from pypsa_app.backend.boot import check_server_infrastructure
from pypsa_app.backend.settings import (
    FEEDBACK_SINK_LOCAL_DEFAULT,
    Settings,
    registration_verification_problem,
)
from tests.support.settings import BUCKET_SETTINGS

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def _auth_kwargs(**overrides: object) -> dict[str, object]:
    """A fully valid auth-enabled configuration, with per-test overrides."""
    base: dict[str, object] = {
        "mode": "server",
        "database_url": POSTGRES_URL,
        "redis_url": REDIS_URL,
        **BUCKET_SETTINGS,
    }
    base.update(overrides)
    return base


def test_defaults_keep_auth_and_registration_disabled() -> None:
    s = Settings()
    assert s.auth_enabled is False
    assert s.auth_registration_enabled is False


def test_auth_enabled_with_full_stack_is_accepted() -> None:
    s = Settings(**_auth_kwargs())
    assert s.auth_enabled is True


def test_server_mode_with_sqlite_constructs() -> None:
    s = Settings(**_auth_kwargs(database_url="sqlite:////tmp/x.db"))
    assert s.auth_enabled is True


def test_server_infrastructure_accepts_the_full_stack() -> None:
    check_server_infrastructure(Settings(**_auth_kwargs()))


def test_server_infrastructure_is_a_no_op_in_local_mode() -> None:
    check_server_infrastructure(Settings())


def test_server_infrastructure_rejects_sqlite() -> None:
    settings = Settings(**_auth_kwargs(database_url="sqlite:////tmp/x.db"))
    with pytest.raises(RuntimeError, match="postgresql"):
        check_server_infrastructure(settings)


def test_server_infrastructure_requires_redis() -> None:
    settings = Settings(**_auth_kwargs(redis_url=None))
    with pytest.raises(RuntimeError, match="REDIS_URL is required for MODE=server"):
        check_server_infrastructure(settings)


def test_registration_without_auth_raises() -> None:
    with pytest.raises(ValueError, match="AUTH_REGISTRATION_ENABLED"):
        Settings(auth_registration_enabled=True)


def test_registration_with_auth_is_accepted() -> None:
    s = Settings(**_auth_kwargs(auth_registration_enabled=True, smtp_host="mail"))
    assert s.auth_registration_enabled is True
    assert registration_verification_problem(s) is None


def test_registration_with_verification_needs_smtp() -> None:
    # Builds, since a stored override may still supply SMTP.
    s = Settings(**_auth_kwargs(auth_registration_enabled=True))

    problem = registration_verification_problem(s)

    assert problem is not None
    assert "SMTP_HOST" in problem
    assert "AUTH_REGISTRATION_VERIFY_EMAIL" in problem
    assert "AUTH_REGISTRATION_ENABLED" in problem


def test_registration_without_verification_needs_no_smtp() -> None:
    s = Settings(
        **_auth_kwargs(
            auth_registration_enabled=True, auth_registration_verify_email=False
        )
    )
    assert s.smtp_enabled is False
    assert registration_verification_problem(s) is None


def test_verification_default_is_harmless_with_registration_off() -> None:
    s = Settings(**_auth_kwargs())
    assert s.auth_registration_verify_email is True
    assert registration_verification_problem(s) is None


def test_local_mode_ignores_the_verification_guard() -> None:
    s = Settings()
    assert s.auth_registration_verify_email is True
    assert registration_verification_problem(s) is None


def test_worker_defaults() -> None:
    s = Settings()
    assert s.worker_kind_set == {"run", "task", "turn"}
    assert s.worker_caps == {"run": 2, "task": 2, "turn": 4}


def test_worker_kinds_parse_a_subset() -> None:
    s = Settings(worker_kinds=" task ")
    assert s.worker_kind_set == {"task"}


@pytest.mark.parametrize("kinds", ["bogus", "run,bogus", "", "settle", "delivery"])
def test_worker_kinds_reject_unknown_or_empty(kinds: str) -> None:
    with pytest.raises(ValidationError, match="WORKER_KINDS"):
        Settings(worker_kinds=kinds)


def test_worker_runs_zero_is_accepted() -> None:
    s = Settings(worker_runs=0)
    assert s.worker_caps == {"run": 0, "task": 2, "turn": 4}


def test_worker_caps_reject_negative_and_non_integer() -> None:
    with pytest.raises(ValidationError):
        Settings(worker_tasks=-1)
    with pytest.raises(ValidationError):
        Settings(worker_runs="many")


# --- Exec runtime ---------------------------------------------------------

EXEC_HOST = {"exec_host_url": "http://exec-host:8000", "exec_host_secret": "s" * 16}


def test_exec_runtime_defaults_to_disabled() -> None:
    s = Settings()
    assert s.exec_runtime == "disabled"
    assert s.exec_active is True


def test_exec_runtime_rejects_unknown_literal() -> None:
    with pytest.raises(ValidationError):
        Settings(**_auth_kwargs(exec_runtime="gvisor", **EXEC_HOST))


def test_resolved_exec_runtime_pins_local_mode_to_unsafe_process() -> None:
    s = Settings()
    assert s.is_local is True
    assert s.exec_runtime == "disabled"
    assert s.resolved_exec_runtime == "unsafe-process"


def test_resolved_exec_runtime_uses_exec_runtime_in_server_mode() -> None:
    s = Settings(**_auth_kwargs(exec_runtime="microvm", **EXEC_HOST))
    assert s.resolved_exec_runtime == "microvm"
    assert s.exec_active is True


def test_resolved_exec_runtime_server_mode_defaults_to_disabled() -> None:
    s = Settings(**_auth_kwargs())
    assert s.resolved_exec_runtime == "disabled"
    assert s.exec_active is False


@pytest.mark.parametrize("runtime", ["unsafe-process", "microvm"])
def test_server_exec_runtime_without_exec_host_url_raises(runtime: str) -> None:
    settings = Settings(**_auth_kwargs(exec_runtime=runtime))
    with pytest.raises(RuntimeError, match="EXEC_HOST_URL"):
        check_server_infrastructure(settings)


def test_server_exec_runtime_without_exec_host_secret_raises() -> None:
    settings = Settings(
        **_auth_kwargs(
            exec_runtime="unsafe-process", exec_host_url="http://exec-host:8000"
        )
    )
    with pytest.raises(RuntimeError, match="EXEC_HOST_SECRET"):
        check_server_infrastructure(settings)


def test_server_exec_host_url_alone_requires_the_secret() -> None:
    """A set URL needs its secret even when runs and the assistant are off."""
    settings = Settings(
        **_auth_kwargs(exec_runtime="disabled", exec_host_url="http://exec-host:8000")
    )
    with pytest.raises(RuntimeError, match="EXEC_HOST_SECRET"):
        check_server_infrastructure(settings)


def test_server_exec_runtime_with_exec_host_is_accepted() -> None:
    s = Settings(**_auth_kwargs(exec_runtime="unsafe-process", **EXEC_HOST))
    assert s.exec_runtime == "unsafe-process"
    assert s.exec_host_url == "http://exec-host:8000"


def test_local_mode_rejects_an_explicit_exec_runtime() -> None:
    with pytest.raises(ValueError, match=r"EXEC_RUNTIME.*MODE=local"):
        Settings(exec_runtime="unsafe-process")


# --- OIDC ---------------------------------------------------------------


def test_oidc_disabled_by_default() -> None:
    s = Settings()
    assert s.oidc_enabled is False


def test_partial_oidc_config_raises() -> None:
    with pytest.raises(ValueError, match="OIDC_ISSUER_URL"):
        Settings(**_auth_kwargs(oidc_issuer_url="https://issuer.example"))


def test_partial_oidc_config_missing_secret_raises() -> None:
    with pytest.raises(ValueError, match="OIDC_ISSUER_URL"):
        Settings(
            **_auth_kwargs(
                oidc_issuer_url="https://issuer.example",
                oidc_client_id="client",
            )
        )


def test_oidc_only_without_oidc_raises() -> None:
    with pytest.raises(ValueError, match="OIDC_ONLY"):
        Settings(**_auth_kwargs(oidc_only=True))


def test_full_oidc_config_is_accepted_and_enabled() -> None:
    s = Settings(
        **_auth_kwargs(
            oidc_issuer_url="https://issuer.example",
            oidc_client_id="client",
            oidc_client_secret="secret",
        )
    )
    assert s.oidc_enabled is True


def test_oidc_only_with_full_oidc_config_is_accepted() -> None:
    s = Settings(
        **_auth_kwargs(
            oidc_issuer_url="https://issuer.example",
            oidc_client_id="client",
            oidc_client_secret="secret",
            oidc_only=True,
        )
    )
    assert s.oidc_only is True


def test_oidc_fields_are_server_only() -> None:
    with pytest.raises(ValueError, match="server-mode setting"):
        Settings(
            oidc_issuer_url="https://issuer.example",
            oidc_client_id="client",
            oidc_client_secret="secret",
            oidc_provider_name="Acme SSO",
            oidc_jit_enabled=False,
            oidc_only=True,
            oidc_initial_admin="admin@example.com",
        )


def test_worker_kinds_accept_the_in_loop_kinds() -> None:
    s = Settings(worker_kinds="turn,task", worker_turns=0)
    assert s.worker_kind_set == {"turn", "task"}
    assert s.worker_caps["turn"] == 0


def test_worker_kinds_reject_the_retired_cell_run_kind() -> None:
    with pytest.raises(ValidationError):
        Settings(worker_kinds="run,cell_run")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" example.com , hooks.myorg.dev ,,", ["example.com", "hooks.myorg.dev"]),
        ("", []),
        ("Example.com, HOOKS.MyOrg.dev", ["example.com", "hooks.myorg.dev"]),
    ],
)
def test_resolved_callback_domains(raw: str, expected: list[str]) -> None:
    s = Settings(**_auth_kwargs(callback_url_allowed_domains=raw))
    assert s.resolved_callback_domains == expected


def test_telemetry_level_defaults_to_off_and_needs_no_salt() -> None:
    assert Settings().telemetry_level == "off"


@pytest.mark.parametrize("level", ["metadata", "content"])
@pytest.mark.parametrize("salt", [None, ""])
def test_a_telemetry_level_without_a_salt_is_rejected(
    level: str, salt: str | None
) -> None:
    with pytest.raises(ValidationError, match="TELEMETRY_SALT"):
        Settings(telemetry_level=level, telemetry_salt=salt)


def test_a_telemetry_level_with_a_salt_is_accepted() -> None:
    s = Settings(telemetry_level="metadata", telemetry_salt="x")
    assert s.telemetry_salt.get_secret_value() == "x"


def test_feedback_sink_defaults_to_the_public_feedback_endpoint_in_local_mode() -> None:
    s = Settings(mode="local")
    assert s.feedback_sink == "https://feedback.pypsa.org/api/feedback"
    assert s.feedback_enabled is True


def test_feedback_sink_has_no_default_in_server_mode() -> None:
    s = Settings(**_auth_kwargs())
    assert s.feedback_sink is None
    assert s.feedback_enabled is False


@pytest.mark.parametrize(
    "sink", ["https://console.example/api/feedback", "http://127.0.0.1:9/api/feedback"]
)
def test_feedback_sink_accepts_https_or_loopback_http(sink: str) -> None:
    assert Settings(mode="local", feedback_sink=sink).feedback_sink == sink


@pytest.mark.parametrize(
    "sink", ["http://console.example/api/feedback", "console.example/api/feedback"]
)
def test_feedback_sink_refuses_cleartext_remote(sink: str) -> None:
    with pytest.raises(ValidationError, match="FEEDBACK_SINK"):
        Settings(mode="local", feedback_sink=sink)


def test_empty_feedback_sink_turns_feedback_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FEEDBACK_SINK", "")
    assert Settings(mode="local").feedback_enabled is False


def test_empty_feedback_sink_in_dotenv_turns_feedback_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("FEEDBACK_SINK", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("FEEDBACK_SINK=\n")
    s = Settings(mode="local", _env_file=env_file)  # type: ignore[call-arg]
    assert s.feedback_enabled is False


def test_feedback_sink_env_overrides_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("FEEDBACK_SINK=https://console.example/api/feedback\n")
    monkeypatch.setenv("FEEDBACK_SINK", "")
    s = Settings(mode="local", _env_file=env_file)  # type: ignore[call-arg]
    assert s.feedback_enabled is False
    monkeypatch.delenv("FEEDBACK_SINK")
    s = Settings(mode="local", _env_file=env_file)  # type: ignore[call-arg]
    assert s.feedback_sink == "https://console.example/api/feedback"


def test_feedback_pseudonymized_only_in_server_mode() -> None:
    assert Settings(**_auth_kwargs()).feedback_pseudonymized is True
    assert Settings(mode="local").feedback_pseudonymized is False


def test_feedback_sink_bearer_is_none_without_token_or_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)
    assert Settings().feedback_sink_bearer is None


def test_feedback_sink_bearer_parses_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_HEADERS", "X-Other=1,Authorization=Bearer%20abc123"
    )
    monkeypatch.setenv("FEEDBACK_SINK", "https://console.example/api/feedback")
    assert Settings().feedback_sink_bearer == "abc123"


def test_default_sink_never_gets_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The OTLP bearer is for the user's collector, not the public feedback endpoint."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20abc123")
    monkeypatch.delenv("FEEDBACK_SINK", raising=False)
    local = Settings(mode="local")
    assert local.feedback_sink == FEEDBACK_SINK_LOCAL_DEFAULT
    assert local.feedback_sink_bearer is None


def test_feedback_sink_token_wins_over_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20abc123")
    assert Settings(feedback_sink_token="tok").feedback_sink_bearer == "tok"
