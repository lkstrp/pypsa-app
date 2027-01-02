"""The generated .env.example boots the server mode it declares.

Functions are imported straight from tools.generate_settings_docs, the same
way tests/backend/test_regenerate_migration.py imports tools.regenerate_migration.
No subprocess, so a red assertion points at the generator, not a script exit
code.
"""

import os
import re
from pathlib import Path

import pytest

from pypsa_app.backend.settings import (
    CATEGORY_ORDER,
    DERIVED_DATABASE_URL,
    FIELDS,
    Settings,
)
from runner._vm import VmSettings
from runner.exechost._settings import ExecHostSettings
from tools.generate_settings_docs import generate_docs, generate_env

_ENV_VAR_RE = re.compile(r"^(?:# )?([A-Z_][A-Z0-9_]*)=", re.MULTILINE)

_BUCKET_KEYS = (
    "PYPSA_APP_STORE_BUCKET_ENDPOINT",
    "PYPSA_APP_STORE_BUCKET_NAME",
    "PYPSA_APP_STORE_BUCKET_ACCESS_KEY_ID",
    "PYPSA_APP_STORE_BUCKET_SECRET_ACCESS_KEY",
)


def _expected_env_keys() -> set[str]:
    """Every env var name the settings classes render."""
    keys = {spec.env_var for spec in FIELDS.values()}
    keys |= {
        "EXEC_RUNTIME" if name == "runtime" else f"EXEC_HOST_{name.upper()}"
        for name in ExecHostSettings.model_fields
    }
    keys |= {f"VM_{name.upper()}" for name in VmSettings.model_fields}
    return keys


def _doc_rows() -> list[tuple[str, list[str]]]:
    """(section heading, table cells) of every variable row in the docs."""
    rows = []
    heading = ""
    for line in generate_docs().splitlines():
        if line.startswith("## "):
            heading = line[3:]
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("| `") and len(cells) == 5:
            cells[0] = cells[0].strip("`")
            rows.append((heading, cells))
    return rows


def test_generated_env_boots_the_server_mode_it_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A developer's shell may already export any of these case-insensitively
    # (Settings has case_sensitive=False), and real env outranks _env_file, so
    # scrub them here to make the constructed Settings reflect only the generated file.
    for key in list(os.environ):
        if key.upper().startswith("PYPSA_APP_"):
            monkeypatch.delenv(key)
    # The values the example leaves commented, the operator brings them.
    for name in _BUCKET_KEYS:
        monkeypatch.setenv(name, "https://s3.example.org")
    monkeypatch.setenv(
        "PYPSA_APP_STORE_FILE_HOST_KEYS",
        '[{"kid": "k1", "secret": "' + "s" * 32 + '"}]',
    )

    env_path = tmp_path / ".env.example"
    env_path.write_text(generate_env())

    settings = Settings(_env_file=env_path)

    assert settings.mode == "server"
    assert settings.infra.database_url.startswith("postgresql")


def test_the_generated_env_names_no_bucket_of_its_own() -> None:
    """A made-up bucket would let compose start against one that does not exist."""
    lines = generate_env().splitlines()

    for name in _BUCKET_KEYS:
        assert [line for line in lines if line.startswith(f"{name}=")] == []
        assert [line for line in lines if line.startswith(f"# {name}=")] != []


def test_every_settings_field_appears_exactly_once_in_generate_env() -> None:
    """Every settings class renders each field exactly once."""
    env_text = generate_env()
    matches = _ENV_VAR_RE.findall(env_text)
    counts = {name: matches.count(name) for name in set(matches)}

    for key in _expected_env_keys():
        assert counts.get(key) == 1, f"{key} should appear once in generate_env()"


def test_no_sentinel_in_generated_output() -> None:
    assert DERIVED_DATABASE_URL not in generate_env()
    assert DERIVED_DATABASE_URL not in generate_docs()


def test_every_field_has_one_docs_row_with_its_category_mode_and_editable() -> None:
    rows = _doc_rows()
    for spec in FIELDS.values():
        found = [(h, *cells[3:]) for h, cells in rows if cells[0] == spec.env_var]
        assert found == [(spec.category, spec.scope, spec.editable)], spec.name
    app_sections = [h for h, _ in rows if h in CATEGORY_ORDER]
    ordered = [c for c in CATEGORY_ORDER if c in app_sections]
    assert list(dict.fromkeys(app_sections)) == ordered


def test_exec_host_rows_keep_their_own_names_next_to_the_app_ones() -> None:
    rows = {cells[0]: cells[3] for _, cells in _doc_rows()}
    assert rows["EXEC_RUNTIME"] == "exec-host"
    assert rows["EXEC_HOST_SECRET"] == "exec-host"
    assert rows["PYPSA_APP_RUNS_EXEC_RUNTIME"] == "server"
    assert rows["PYPSA_APP_RUNS_EXEC_HOST_SECRET"] == "server"


def test_committed_docs_match_the_generator() -> None:
    committed = Path(__file__).parents[2] / "docs" / "configuration.md"
    assert committed.read_text() == generate_docs()
