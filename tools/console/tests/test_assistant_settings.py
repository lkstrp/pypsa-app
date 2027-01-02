"""Tests for carrying the app's own assistant connection into a launched batch."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from console.llm import read_assistant_settings, sqlite_path

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _app_db(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(sqlite_path(data_dir))
    con.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT);
        CREATE TABLE user_settings (user_id TEXT, key TEXT, value TEXT);
        CREATE TABLE runtime_settings (
            key TEXT PRIMARY KEY, value TEXT, sent_to TEXT
        );
        CREATE TABLE agent_models (
            id TEXT PRIMARY KEY,
            probe_status TEXT,
            probe_message TEXT,
            probe_checked_at TIMESTAMP
        );
        """
    )
    return con


def _save_key(con: sqlite3.Connection, key: str, url: str) -> None:
    """Store an instance key as the app does, with the address it was saved for."""
    con.execute(
        "INSERT INTO runtime_settings VALUES ('agent.llm_api_key', ?, ?)",
        (json.dumps(key), json.dumps({"agent.llm_base_url": url})),
    )


def test_reads_connection_and_models_with_the_standard_tier_first(
    tmp_path: Path,
) -> None:
    con = _app_db(tmp_path)
    con.execute("INSERT INTO users VALUES ('u1', 'system')")
    con.execute(
        "INSERT INTO user_settings VALUES ('u1', 'agent_llm_api_key', 'user-key')"
    )
    con.execute(
        "INSERT INTO runtime_settings (key, value) VALUES "
        "('agent.llm_base_url', '\"http://llm/v1\"')"
    )
    _save_key(con, "instance-key", "http://llm/v1")
    con.execute(
        "INSERT INTO runtime_settings (key, value) VALUES "
        "('agent.model_tiers', '{\"standard\": \"main\"}')"
    )
    con.execute("INSERT INTO agent_models (id) VALUES ('cheap')")
    con.execute("INSERT INTO agent_models (id) VALUES ('main')")
    con.commit()
    con.close()

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.base_url == "http://llm/v1"
    assert settings.api_key == "instance-key"
    assert settings.models == ["main", "cheap"]


def test_an_instance_key_goes_only_to_the_address_it_was_saved_for(
    tmp_path: Path,
) -> None:
    con = _app_db(tmp_path)
    # The app's environment set the URL, so the data dir has no row for it.
    _save_key(con, "key-for-a", "https://a.example/v1")
    con.execute("INSERT INTO agent_models (id) VALUES ('main')")
    con.commit()
    con.close()

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.base_url == "https://a.example/v1"
    assert settings.api_key == "key-for-a"


def test_returns_none_without_a_db_a_key_or_models(tmp_path: Path) -> None:
    assert read_assistant_settings(tmp_path / "nowhere") is None
    con = _app_db(tmp_path)
    con.execute(
        "INSERT INTO runtime_settings (key, value) VALUES "
        "('agent.llm_base_url', '\"http://llm\"')"
    )
    con.commit()
    con.close()
    assert read_assistant_settings(tmp_path) is None


def test_reads_a_legacy_data_dir_with_the_models_setting_and_default_url(
    tmp_path: Path,
) -> None:
    con = _app_db(tmp_path)
    con.execute("DROP TABLE agent_models")
    con.execute("INSERT INTO users VALUES ('u1', 'system')")
    con.execute("INSERT INTO user_settings VALUES ('u1', 'agent_llm_api_key', 'k')")
    con.execute("INSERT INTO user_settings VALUES ('u1', 'agent_llm_models', 'a, b')")
    con.commit()
    con.close()

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.base_url == "https://openrouter.ai/api/v1"
    assert settings.models == ["a", "b"]


def test_ignores_flat_runtime_setting_keys_the_app_ignores(tmp_path: Path) -> None:
    con = _app_db(tmp_path)
    con.execute(
        "INSERT INTO runtime_settings (key, value) VALUES "
        "('agent_llm_api_key', '\"stale-key\"')"
    )
    con.execute("INSERT INTO agent_models (id) VALUES ('main')")
    con.commit()
    con.close()
    assert read_assistant_settings(tmp_path) is None


def test_reads_the_models_by_id_without_a_tier_map(tmp_path: Path) -> None:
    con = _app_db(tmp_path)
    _save_key(con, "k", "https://openrouter.ai/api/v1")
    con.execute("INSERT INTO agent_models (id) VALUES ('main')")
    con.execute("INSERT INTO agent_models (id) VALUES ('cheap')")
    con.commit()
    con.close()

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.models == ["cheap", "main"]


def test_an_env_pinned_tier_map_puts_its_standard_model_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    con = _app_db(tmp_path)
    _save_key(con, "k", "https://openrouter.ai/api/v1")
    con.execute(
        "INSERT INTO runtime_settings (key, value) VALUES "
        "('agent.model_tiers', '{\"standard\": \"cheap\"}')"
    )
    con.execute("INSERT INTO agent_models (id) VALUES ('cheap')")
    con.execute("INSERT INTO agent_models (id) VALUES ('main')")
    con.commit()
    con.close()
    monkeypatch.setenv("PYPSA_APP_AGENT_MODEL_TIERS", '{"standard": "main"}')

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.models == ["main", "cheap"]
