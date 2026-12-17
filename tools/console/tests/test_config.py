"""Tests for ConsoleConfig - env-var loading and auth-credential validation."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

import pytest
from pydantic import ValidationError

from console import __main__ as entry
from console.config import ConsoleConfig, bind_allowed


def _clear_eval_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith(("CONSOLE_", "TESTBENCH_")):
            monkeypatch.delenv(key, raising=False)


def test_defaults_load_with_empty_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    config = ConsoleConfig()
    assert config.app_url == "http://localhost:8000"
    assert config.app_user is None
    assert config.workflow_url == "https://github.com/PyPSA/pypsa-eur"
    assert config.sim_model == "claude-sonnet-4-5"
    assert config.max_turns == 22
    assert config.max_oracle == 2
    assert config.token_cap == 8_000_000
    assert config.auth_enabled is False
    assert config.data_dir == Path.home() / ".console"
    assert config.host == "127.0.0.1"
    assert config.port == 4318
    assert config.db_path == config.data_dir / "spans.sqlite"
    assert config.endpoint == "http://127.0.0.1:4318"


def test_app_user_without_password_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("CONSOLE_APP_USER", "alice")
    with pytest.raises(ValidationError):
        ConsoleConfig()


def test_a_legacy_testbench_variable_refuses_to_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("TESTBENCH_RECEIVER_TOKEN", "secret")
    with pytest.raises(ValidationError, match="CONSOLE_RECEIVER_TOKEN"):
        ConsoleConfig()


@pytest.mark.parametrize(
    "key",
    [
        "CONSOLE_RETENTION_DAYS",
        "CONSOLE_APP_SERVICE_NAME",
        "CONSOLE_RESULTS_DIR",
        "CONSOLE_INSTANCE_DATA_DIR",
    ],
)
def test_a_removed_console_variable_refuses_to_load(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv(key, "30")
    with pytest.raises(ValidationError, match=key):
        ConsoleConfig()


def test_a_removed_testbench_variable_points_at_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("TESTBENCH_RETENTION_DAYS", "30")
    with pytest.raises(ValidationError) as err:
        ConsoleConfig()
    assert "CONSOLE_RETENTION_DAYS" not in str(err.value)
    assert "Settings" in str(err.value)


def test_all_three_credentials_enable_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("CONSOLE_APP_USER", "alice")
    monkeypatch.setenv("CONSOLE_APP_EMAIL", "alice@example.com")
    monkeypatch.setenv("CONSOLE_APP_PASSWORD", "secret")
    config = ConsoleConfig()
    assert config.auth_enabled is True


def test_serve_binds_the_configured_host_and_trusts_forwarded_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(entry.uvicorn, "run", lambda _app, **kw: calls.append(kw))
    monkeypatch.setenv("CONSOLE_HOST", "0.0.0.0")
    monkeypatch.setenv("CONSOLE_FORWARDED_ALLOW_IPS", "10.0.0.1,10.0.0.2")

    entry.serve(ConsoleConfig())

    assert calls == [
        {
            "host": "0.0.0.0",
            "port": 4318,
            "proxy_headers": True,
            "forwarded_allow_ips": "10.0.0.1,10.0.0.2",
        }
    ]


def test_sim_config_falls_back_to_the_assistants_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from console.llm import sim_config

    monkeypatch.setenv("CONSOLE_ASSISTANT_BASE_URL", "http://llm/v1")
    monkeypatch.setenv("CONSOLE_ASSISTANT_API_KEY", "k")
    monkeypatch.setenv("CONSOLE_ASSISTANT_MODELS", "main,cheap")
    config = ConsoleConfig()
    resolved = sim_config(config)
    assert resolved.sim_base_url == "http://llm/v1"
    assert resolved.sim_api_key == "k"
    assert resolved.sim_model == "main"

    monkeypatch.setenv("CONSOLE_SIM_MODEL", "judge-x")
    assert sim_config(ConsoleConfig()).sim_model == "judge-x"

    monkeypatch.setenv("CONSOLE_SIM_API_KEY", "own")
    monkeypatch.setenv("CONSOLE_SIM_BASE_URL", "http://sim/v1")
    own = sim_config(ConsoleConfig())
    assert own.sim_base_url == "http://sim/v1"
    assert own.sim_api_key == "own"


def test_console_app_url_is_read_and_eval_app_url_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVAL_APP_URL", "http://ignored")
    monkeypatch.setenv("CONSOLE_APP_URL", "http://used")
    config = ConsoleConfig()
    assert config.app_url == "http://used"


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("localhost", True),
        ("0.0.0.0", False),
        ("192.168.1.20", False),
    ],
)
def test_bind_allowed_needs_loopback_or_a_proxy_flag(
    host: str,
    loopback: bool,  # noqa: FBT001 - parametrized
) -> None:
    assert bind_allowed(host, behind_proxy=False) is loopback
    assert bind_allowed(host, behind_proxy=True) is True


def test_behind_proxy_is_off_unless_the_environment_sets_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_eval_env(monkeypatch)
    assert ConsoleConfig().behind_proxy is False
    monkeypatch.setenv("CONSOLE_BEHIND_PROXY", "true")
    assert ConsoleConfig().behind_proxy is True


def test_every_url_default_is_loopback_or_a_provider_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_eval_env(monkeypatch)
    allowed_hosts = {"localhost", "127.0.0.1", "api.anthropic.com", "github.com"}
    urls = {
        name: value
        for name, value in ConsoleConfig().model_dump().items()
        if name.endswith("_url") and value is not None
    }

    assert urls, "no URL defaults found"
    for name, value in urls.items():
        assert urlparse(value).hostname in allowed_hosts, name
