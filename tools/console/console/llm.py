"""The LLM provider the sim user falls back on.

It is `CONSOLE_ASSISTANT_*`, or the connection an app data dir holds.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from pathlib import Path

    from console.config import ConsoleConfig

_DB_FILE = "pypsa-app.db"


def sqlite_path(data_dir: Path) -> Path:
    """Where local mode keeps its database under a data dir."""
    return data_dir / _DB_FILE


class AssistantSettings(BaseModel):
    """A provider connection and model list, as another data dir configured it."""

    base_url: str
    api_key: str
    models: list[str]


# The app's own runtime-setting keys and model table.
_BASE_URL_FIELD = "agent.llm_base_url"
_API_KEY_FIELD = "agent.llm_api_key"
_KEY_LEGACY_MODELS = "agent_llm_models"
_TIERS_FIELD = "agent.model_tiers"
# The app pins a setting given in its env, and stores no row for it then.
_TIERS_ENV = "PYPSA_APP_AGENT_MODEL_TIERS"
# The system user's `user_settings` rows predate the dotted keys.
_LEGACY_USER_KEYS = {
    "agent_llm_base_url": _BASE_URL_FIELD,
    "agent_llm_api_key": _API_KEY_FIELD,
}
# A data dir with no base URL override runs on the app's env default.
_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def _decode(raw: object) -> object:
    try:
        return json.loads(str(raw))
    except ValueError:
        return None


def _saved_for(sent_to: object) -> str | None:
    """Return the base URL in a key row's `sent_to`, the only one the key may go to."""
    endpoints = _decode(sent_to)
    url = endpoints.get(_BASE_URL_FIELD) if isinstance(endpoints, dict) else None
    return url if isinstance(url, str) and url else None


def _model_ids(con: sqlite3.Connection) -> list[str]:
    try:
        rows = con.execute("SELECT id FROM agent_models ORDER BY id").fetchall()
    except sqlite3.Error:
        return []
    return [str(model_id) for (model_id,) in rows]


def _standard_first(models: list[str], stored: dict[str, object]) -> list[str]:
    """Move the standard tier's model to the front, the env map winning."""
    pinned = _decode(os.environ.get(_TIERS_ENV, ""))
    tiers = pinned if isinstance(pinned, dict) else stored
    standard = tiers.get("standard")
    if isinstance(standard, str) and standard in models:
        return [standard, *(m for m in models if m != standard)]
    return models


def read_assistant_settings(data_dir: Path) -> AssistantSettings | None:
    """Return the assistant connection another app data dir holds.

    It is read from its SQLite file read-only (it may be served by a running
    instance). Returns None when there is no such file or no connection in it.

    An instance-wide `runtime_settings` row wins over the system user's own
    `user_settings` row. Its value is JSON-encoded, so a string setting reads
    back through `json.loads`. An instance key comes with the base URL it was saved
    for, since the app's environment may have set that one, and is skipped without
    it. The enabled models come from `agent_models` by id, the `agent.model_tiers`
    standard model first, `PYPSA_APP_AGENT_MODEL_TIERS` winning over the stored row
    as it does in the app.
    """
    source = sqlite_path(data_dir)
    if not source.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        values: dict[str, str] = {}
        tiers: dict[str, object] = {}
        key_url: str | None = None
        for query, encoded in (
            (
                (
                    "SELECT s.key, s.value, NULL FROM user_settings s "
                    "JOIN users u ON u.id = s.user_id WHERE u.username = 'system'"
                ),
                False,
            ),
            ("SELECT key, value, sent_to FROM runtime_settings", True),
        ):
            try:
                rows = con.execute(query).fetchall()
            except sqlite3.Error:
                continue
            for key, raw, sent_to in rows:
                value = _decode(raw) if encoded else raw
                if encoded and key == _TIERS_FIELD and isinstance(value, dict):
                    tiers = value
                    continue
                if value and encoded and key == _API_KEY_FIELD:
                    key_url = _saved_for(sent_to)
                    if key_url is None:
                        continue
                if value:
                    name = str(key) if encoded else _LEGACY_USER_KEYS.get(key, key)
                    values[name] = str(value)
        models = _model_ids(con)
    finally:
        con.close()
    base_url = key_url or values.get(_BASE_URL_FIELD) or _DEFAULT_BASE_URL
    api_key = values.get(_API_KEY_FIELD)
    models = _standard_first(models, tiers)
    if not models and values.get(_KEY_LEGACY_MODELS):
        # Before the model table: a comma-separated setting, first the default.
        legacy = values[_KEY_LEGACY_MODELS].split(",")
        models = [m.strip() for m in legacy if m.strip()]
    if not api_key or not models:
        return None
    return AssistantSettings(base_url=base_url, api_key=api_key, models=models)


def assistant_settings(config: ConsoleConfig) -> AssistantSettings | None:
    """Return the provider connection the sim falls back on.

    That is `CONSOLE_ASSISTANT_*` when set, else the connection the app's own
    data dir holds.
    """
    if config.assistant_base_url and config.assistant_model_list:
        return AssistantSettings(
            base_url=config.assistant_base_url,
            api_key=config.assistant_api_key or "",
            models=config.assistant_model_list,
        )
    return read_assistant_settings(config.assistant_from_data_dir)


def sim_config(config: ConsoleConfig) -> ConsoleConfig:
    """Return the config the sim user is built from.

    That is `CONSOLE_SIM_*` when a key is set, else the assistant's own provider
    (and its default model, unless `CONSOLE_SIM_MODEL` names one), so one
    configured endpoint serves both.
    """
    if config.sim_api_key is not None:
        return config
    assistant = assistant_settings(config)
    if assistant is None:
        return config
    update: dict[str, object] = {
        "sim_base_url": assistant.base_url,
        "sim_api_key": assistant.api_key,
    }
    if "sim_model" not in config.model_fields_set:
        update["sim_model"] = assistant.models[0]
    return config.model_copy(update=update)
