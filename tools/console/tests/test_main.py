"""`python -m console` serves directly and takes only --host and --port."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest

from console.__main__ import main
from console.config import ConsoleConfig

if TYPE_CHECKING:
    from pathlib import Path


def test_the_flags_override_the_configured_host_and_port() -> None:
    seen: list[ConsoleConfig] = []

    rc = main(["--host", "127.0.0.2", "--port", "1"], server=seen.append)

    assert rc == 0
    assert (seen[0].host, seen[0].port) == ("127.0.0.2", 1)


def test_without_flags_the_environment_decides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONSOLE_PORT", "4999")
    seen: list[ConsoleConfig] = []

    main([], server=seen.append)

    assert seen[0].port == 4999


def test_there_is_no_eval_command() -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["evals", "run"])
    assert exc_info.value.code == 2


@pytest.mark.parametrize(
    ("variable", "value", "setting"),
    [
        pytest.param(
            "CONSOLE_APP_PASSWORD",
            "example-password-not-a-secret",
            "app_password",
            id="partial-credentials",
        ),
        pytest.param("CONSOLE_PORT", "bogus-port-value", "port", id="port"),
        pytest.param(
            "CONSOLE_NODE_MODELS", "bogus-node-value", "node_models", id="node-models"
        ),
    ],
)
def test_an_invalid_setting_exits_2_and_prints_no_supplied_value(
    variable: str,
    value: str,
    setting: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = "example-token-not-a-secret"
    monkeypatch.setenv("CONSOLE_RECEIVER_TOKEN", token)
    monkeypatch.setenv(variable, value)
    served: list[ConsoleConfig] = []

    rc = main([], server=served.append)

    assert rc == 2
    assert served == []
    err = capsys.readouterr().err
    assert "config error" in err
    assert setting in err
    # Pydantic shortens the input in the middle, so a leak shows only its ends.
    for supplied in (token, value):
        assert supplied[:7] not in err
        assert supplied[-7:] not in err


def test_a_store_file_from_before_the_migrations_exits_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    path: Path = ConsoleConfig().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE spans (span_id TEXT)")
    conn.commit()
    conn.close()

    rc = main([])

    assert rc == 2
    err = capsys.readouterr().err
    assert f"{path} was not created by this console version" in err
    assert "CONSOLE_DATA_DIR" in err


def test_an_unguarded_non_loopback_bind_exits_2_before_serving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CONSOLE_HOST", "0.0.0.0")
    seen: list[ConsoleConfig] = []

    rc = main([], server=seen.append)

    assert rc == 2
    assert seen == []
    assert capsys.readouterr().err.strip() == (
        "refusing to bind 0.0.0.0: set CONSOLE_BEHIND_PROXY=true "
        "when a proxy guards this address"
    )


@pytest.mark.parametrize("token", ["", "   "])
def test_a_blank_receiver_token_exits_2_before_serving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], token: str
) -> None:
    monkeypatch.setenv("CONSOLE_RECEIVER_TOKEN", token)
    seen: list[ConsoleConfig] = []

    rc = main([], server=seen.append)

    assert rc == 2
    assert seen == []
    assert "CONSOLE_RECEIVER_TOKEN" in capsys.readouterr().err


def test_a_non_loopback_bind_serves_when_a_proxy_guards_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONSOLE_HOST", "0.0.0.0")
    monkeypatch.setenv("CONSOLE_BEHIND_PROXY", "true")
    seen: list[ConsoleConfig] = []

    assert main([], server=seen.append) == 0
    assert seen[0].host == "0.0.0.0"
