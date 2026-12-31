"""Settings validation: auth, workers, execution, OIDC, telemetry and feedback."""

import logging
import os
import subprocess
import sys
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
    SettingsConflict,
    explicit,
    field_value_problem,
    registration_verification_problem,
)
from pypsa_app.backend.settings.renamed import RENAMED_ENV
from tests.support.settings import BUCKET_ENV, BUCKET_SETTINGS, merged

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://:pw@localhost:6379/0"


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
        ("RUNS_MAX_DURATION", "123", lambda s: s.runs.max_duration, 123),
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


def test_a_settings_error_never_quotes_the_redis_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYPSA_APP_MODE", "server")
    monkeypatch.setenv("PYPSA_APP_INFRA_REDIS_URL", "redis://:hunter2@r:1/0")
    with pytest.raises(ValidationError, match="PYPSA_APP_APP_BASE_URL") as exc_info:
        Settings()
    assert "hunter2" not in str(exc_info.value)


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


@pytest.mark.parametrize("cwd", [".", "child"], ids=["cwd", "parent"])
def test_importing_the_app_does_not_copy_a_dotenv_into_the_environment(
    tmp_path: Path, cwd: str
) -> None:
    (tmp_path / ".env").write_text("PYPSA_APP_MODE=server\nPYPSA_APP_APP_PORT=8111\n")
    (tmp_path / cwd).mkdir(exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("PYPSA_APP_") and name != "PYTHON_DOTENV_DISABLED"
    }
    env["PYPSA_APP_APP_DATA_DIR"] = str(tmp_path / "data")
    script = (
        "import pypsa_app.backend.main, pypsa\n"
        "from pypsa_app.backend.settings import current\n"
        "print(current().mode, current().app.port)"
    )

    result = subprocess.run(
        [sys.executable, "-P", "-c", script],
        cwd=tmp_path / cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.split() == ["local", str(Settings().app.port)]


def test_an_old_name_in_the_dotenv_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("RUN_SYNC_INTERVAL=5\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(
        ValidationError, match="RUN_SYNC_INTERVAL -> PYPSA_APP_RUNS_SYNC_INTERVAL"
    ):
        Settings(_env_file=".env")


@pytest.mark.parametrize("name", ["missing.env", ".", "a-pipe"])
def test_a_named_env_file_that_is_no_file_fails_the_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    monkeypatch.chdir(tmp_path)
    os.mkfifo("a-pipe")
    monkeypatch.setenv("PYPSA_APP_ENV_FILE", name)
    with pytest.raises(ValueError, match="PYPSA_APP_ENV_FILE"):
        Settings()


def test_an_old_name_in_the_named_env_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "named.env"
    env_file.write_text("RUN_SYNC_INTERVAL=5\n")
    monkeypatch.setenv("PYPSA_APP_ENV_FILE", str(env_file))
    with pytest.raises(ValidationError, match="RUN_SYNC_INTERVAL"):
        Settings()


def test_the_environment_outranks_the_named_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "named.env"
    env_file.write_text(
        "PYPSA_APP_APP_PORT=8111\nPYPSA_APP_AGENT_EXEC_TIMEOUT=77\n"
        "PYPSA_APP_INFRA_FEEDBACK_SINK=\n"
    )
    monkeypatch.setenv("PYPSA_APP_ENV_FILE", str(env_file))
    monkeypatch.setenv("PYPSA_APP_APP_PORT", "8222")
    built = Settings()
    assert built.app.port == 8222
    assert built.agent.exec_timeout == 77
    assert built.infra.feedback_sink == ""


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


# --- Auth ---------------------------------------------------------------


def test_defaults_keep_auth_registration_and_oidc_disabled() -> None:
    s = Settings()
    assert s.auth_enabled is False
    assert s.auth.registration_enabled is False
    assert s.oidc_enabled is False


def test_server_infrastructure_accepts_the_full_stack() -> None:
    check_server_infrastructure(Settings(**_auth_kwargs()))


def test_server_infrastructure_is_a_no_op_in_local_mode() -> None:
    check_server_infrastructure(Settings())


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


@pytest.mark.parametrize("local", [False, True], ids=["server", "local"])
def test_verification_default_is_harmless_with_registration_off(*, local: bool) -> None:
    s = Settings() if local else Settings(**_auth_kwargs())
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


@pytest.mark.parametrize(
    "kinds", ["bogus", "run,bogus", "", "settle", "wake", "run,cell_run,io"]
)
def test_worker_kinds_reject_unknown_or_empty(kinds: str) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_RUNS_WORKER_KINDS"):
        Settings(runs={"worker_kinds": kinds})


def test_worker_caps_reject_negative_and_non_integer() -> None:
    with pytest.raises(ValidationError):
        Settings(runs={"worker_tasks": -1})
    with pytest.raises(ValidationError):
        Settings(runs={"worker_runs": "many"})


# --- Exec runtime ---------------------------------------------------------


def _exec(runtime: str, **host: str) -> dict[str, Any]:
    return _auth_kwargs(runs={"exec_runtime": runtime, **host})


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


# --- OIDC ---------------------------------------------------------------


@pytest.mark.parametrize(
    "auth",
    [
        {"oidc_issuer_url": "https://issuer.example"},
        {"oidc_issuer_url": "https://issuer.example", "oidc_client_id": "client"},
    ],
    ids=["issuer-only", "missing-secret"],
)
def test_partial_oidc_config_raises(auth: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ISSUER_URL"):
        Settings(**_auth_kwargs(auth=auth))


def test_oidc_only_without_oidc_raises() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ONLY"):
        Settings(**_auth_kwargs(auth={"oidc_only": True}))


FULL_OIDC = {
    "oidc_issuer_url": "https://issuer.example",
    "oidc_client_id": "client",
    "oidc_client_secret": "secret",
}


@pytest.mark.parametrize("oidc_only", [False, True])
def test_full_oidc_config_is_accepted_and_enabled(*, oidc_only: bool) -> None:
    s = Settings(**_auth_kwargs(auth={**FULL_OIDC, "oidc_only": oidc_only}))
    assert s.oidc_enabled is True
    assert s.auth.oidc_only is oidc_only


def test_worker_kinds_accept_the_in_loop_kinds() -> None:
    s = Settings(runs={"worker_kinds": "turn,task,io", "worker_turns": 0})
    assert s.worker_kind_set == {"turn", "task", "io"}
    assert s.worker_caps["turn"] == 0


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


def test_empty_feedback_sink_in_dotenv_turns_feedback_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PYPSA_APP_INFRA_FEEDBACK_SINK", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("PYPSA_APP_INFRA_FEEDBACK_SINK=\n")
    s = Settings(mode="local", _env_file=env_file)
    assert s.feedback_enabled is False


def test_feedback_sink_env_overrides_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PYPSA_APP_INFRA_FEEDBACK_SINK=https://console.example/api/feedback\n"
    )
    monkeypatch.setenv("PYPSA_APP_INFRA_FEEDBACK_SINK", "")
    s = Settings(mode="local", _env_file=env_file)
    assert s.feedback_enabled is False
    monkeypatch.delenv("PYPSA_APP_INFRA_FEEDBACK_SINK")
    s = Settings(mode="local", _env_file=env_file)
    assert s.infra.feedback_sink == "https://console.example/api/feedback"


def test_feedback_pseudonymized_only_in_server_mode() -> None:
    assert Settings(**_auth_kwargs()).feedback_pseudonymized is True
    assert Settings(mode="local").feedback_pseudonymized is False


@pytest.mark.parametrize(
    ("header", "token", "bearer"),
    [
        (None, None, None),
        (None, "tok", "tok"),
        ("Authorization=Bearer%20abc123", "tok", "tok"),
    ],
    ids=["neither", "token", "token-beats-header"],
)
def test_feedback_sink_bearer_is_the_token_or_none(
    monkeypatch: pytest.MonkeyPatch,
    header: str | None,
    token: str | None,
    bearer: str | None,
) -> None:
    if header is None:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)
    else:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", header)
    infra = {"feedback_sink_token": token} if token else {}
    assert Settings(infra=infra).feedback_sink_bearer == bearer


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


def test_default_sink_never_gets_the_otlp_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The OTLP bearer is for the user's collector, not the public feedback endpoint."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20abc123")
    monkeypatch.delenv("PYPSA_APP_INFRA_FEEDBACK_SINK", raising=False)
    local = Settings(mode="local")
    assert local.infra.feedback_sink == FEEDBACK_SINK_LOCAL_DEFAULT
    assert local.feedback_sink_bearer is None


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


@pytest.mark.parametrize(
    ("url", "stored"),
    [
        ("", ""),
        ("https://katalog.example.org/", "https://katalog.example.org"),
        ("https://example.org/katalog", "https://example.org/katalog"),
        ("http://127.0.0.1:9", "http://127.0.0.1:9"),
        ("http://[::1]:9/", "http://[::1]:9"),
    ],
)
def test_katalog_url_accepts_https_or_loopback_http(url: str, stored: str) -> None:
    assert Settings(mode="local", katalog={"url": url}).katalog.url == stored
    assert field_value_problem("katalog.url", url) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://katalog.example.org",
        "katalog.example.org",
        "https://",
        "https://user:hunter2@katalog.example.org",
        "https://user@katalog.example.org",
        "https://katalog.example.org?token=hunter2",
        "https://katalog.example.org#top",
        "https://katalog.example.org:port",
    ],
)
def test_katalog_url_refuses_other_addresses(url: str) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_KATALOG_URL") as error:
        Settings(mode="local", katalog={"url": url})
    assert "hunter2" not in str(error.value)
    assert field_value_problem("katalog.url", url) is not None


# --- Open sign-up -----------------------------------------------------------


@pytest.mark.parametrize("runtime", ["disabled", "unsafe-process", "microvm"])
@pytest.mark.parametrize("approval", [False, True], ids=["no-approval", "approval"])
@pytest.mark.parametrize("registration", [False, True], ids=["closed", "registration"])
def test_only_open_sign_up_with_unsafe_process_is_refused(
    runtime: str, *, approval: bool, registration: bool
) -> None:
    open_signup = registration and not approval
    kwargs = _auth_kwargs(
        auth={
            "registration_enabled": registration,
            "registration_approval": approval,
        },
        runs={"exec_runtime": runtime},
    )
    if not (open_signup and runtime == "unsafe-process"):
        assert Settings(**kwargs).open_signup is open_signup
        return
    with pytest.raises(ValidationError) as exc_info:
        Settings(**kwargs)
    message = str(exc_info.value)
    assert "PYPSA_APP_AUTH_REGISTRATION_APPROVAL" in message
    assert "PYPSA_APP_RUNS_EXEC_RUNTIME" in message


def test_local_mode_never_has_open_sign_up() -> None:
    assert Settings(mode="local").open_signup is False


def test_full_oidc_with_unsafe_process_is_accepted() -> None:
    """OIDC accounts are vetted by the identity provider, not by this rule."""
    s = Settings(
        **_auth_kwargs(auth=FULL_OIDC, runs={"exec_runtime": "unsafe-process"})
    )
    assert s.open_signup is False


# --- Named conflicts --------------------------------------------------------


_OIDC_FIELDS = (
    "auth.oidc_issuer_url",
    "auth.oidc_client_id",
    "auth.oidc_client_secret",
)
_BUCKET_FIELDS = (
    "store.bucket_endpoint",
    "store.bucket_name",
    "store.bucket_access_key_id",
    "store.bucket_secret_access_key",
)


@pytest.mark.parametrize(
    ("overrides", "fields"),
    [
        pytest.param(
            {"app": {"knowledge_dir": "/nonexistent"}},
            ("app.knowledge_dir",),
            id="knowledge-dir",
        ),
        pytest.param(
            {"app": {"osm_tiles_url": "ftp://tiles"}},
            ("app.osm_tiles_url",),
            id="osm-tiles-url",
        ),
        pytest.param(
            {"app": {"default_model": "nope"}},
            ("app.default_model", "app.knowledge_dir"),
            id="default-model",
        ),
        pytest.param(
            {"runs": {"worker_kinds": "bogus"}},
            ("runs.worker_kinds",),
            id="unknown-worker-kind",
        ),
        pytest.param(
            {"runs": {"worker_kinds": "run"}},
            ("runs.worker_kinds",),
            id="worker-kinds-without-io",
        ),
        pytest.param(
            {"runs": {"worker_io": 0}},
            ("runs.worker_io", "runs.worker_kinds"),
            id="worker-io-zero",
        ),
        pytest.param(
            {"infra": {"telemetry_level": "metadata"}},
            ("infra.telemetry_level", "infra.telemetry_salt"),
            id="telemetry-salt",
        ),
        pytest.param(
            {"store": {"app_url": "http://remote.example"}},
            ("store.app_url",),
            id="cleartext-url",
        ),
        pytest.param(
            {"store": {"file_host_url": ""}},
            ("store.file_host_url",),
            id="no-file-host",
        ),
        pytest.param(
            {"store": {"file_host_keys": []}},
            ("store.file_host_keys",),
            id="no-file-host-keys",
        ),
        pytest.param({"app": {"base_url": ""}}, ("app.base_url",), id="no-base-url"),
        pytest.param(
            {"app": {"base_url": "https://app.example.net"}},
            ("store.file_host_url", "app.base_url"),
            id="file-host-on-app-site",
        ),
        pytest.param(
            {
                "store": {"file_host_url": "http://localhost:8001"},
                "app": {"base_url": "https://app.example.net"},
            },
            ("store.file_host_url", "app.base_url"),
            id="loopback-file-host",
        ),
        pytest.param(
            {"store": {"app_url": "https://[2001:db8::1]"}},
            ("store.app_url",),
            id="unreachable-store-host",
        ),
        pytest.param(
            {"mode": "local", "app": {"bind_host": "0.0.0.0"}},
            ("store.file_host_url", "app.bind_host"),
            id="local-bind-without-file-host",
        ),
        pytest.param(
            {"mode": "local", "app": {"port": 65535}},
            ("app.port", "store.file_host_port"),
            id="derived-file-host-port",
        ),
        pytest.param(
            {"store": {"bucket_name": ""}}, _BUCKET_FIELDS, id="partial-bucket"
        ),
        pytest.param(
            {"auth": {"oidc_client_id": "client"}}, _OIDC_FIELDS, id="partial-oidc"
        ),
        pytest.param(
            {"auth": {"oidc_only": True}},
            ("auth.oidc_only", *_OIDC_FIELDS),
            id="oidc-only",
        ),
        pytest.param(
            {
                "auth": {
                    "registration_enabled": True,
                    "registration_approval": False,
                },
                "runs": {"exec_runtime": "unsafe-process"},
            },
            (
                "auth.registration_approval",
                "auth.registration_enabled",
                "runs.exec_runtime",
            ),
            id="open-sign-up",
        ),
        pytest.param(
            {"mode": "local", "infra": {"redis_url": REDIS_URL}},
            ("infra.redis_url",),
            id="out-of-scope",
        ),
    ],
)
def test_a_conflict_names_its_fields_most_specific_first(
    overrides: dict[str, Any], fields: tuple[str, ...]
) -> None:
    mode = overrides.get("mode")
    kwargs = overrides if mode == "local" else _auth_kwargs(**overrides)

    with pytest.raises(ValidationError) as exc_info:
        Settings(**kwargs)

    (error,) = exc_info.value.errors()
    conflict = error["ctx"]["error"]
    assert isinstance(conflict, SettingsConflict)
    assert conflict.fields == fields


# --- FORWARDED_ALLOW_IPS ----------------------------------------------------


def _forwarded_warnings(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
    value: str | None,
) -> list[str]:
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    if value is not None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", value)
    with caplog.at_level(logging.WARNING, logger=infrastructure.__name__):
        infrastructure.warn_forwarded_allow_ips(settings)
    return [r.getMessage() for r in caplog.records]


@pytest.mark.parametrize("value", ["*", "0.0.0.0/0", "10.0.0.1, ::/0"])
def test_a_server_that_trusts_every_proxy_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    (message,) = _forwarded_warnings(
        monkeypatch, caplog, Settings(**_auth_kwargs()), value
    )
    assert "FORWARDED_ALLOW_IPS" in message


@pytest.mark.parametrize("value", [None, "", "10.0.0.1", "172.18.0.0/16", "proxy/0"])
def test_a_server_that_names_its_proxy_stays_quiet(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    value: str | None,
) -> None:
    settings = Settings(**_auth_kwargs())
    assert _forwarded_warnings(monkeypatch, caplog, settings, value) == []


def test_local_mode_ignores_the_proxy_setting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert _forwarded_warnings(monkeypatch, caplog, Settings(mode="local"), "*") == []
