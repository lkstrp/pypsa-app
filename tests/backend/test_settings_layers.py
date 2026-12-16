"""The layered settings build: defaults, stored overrides, then the environment."""

import logging
from pathlib import Path

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import (
    Settings,
    boot_base,
    build_candidate,
    configured_value,
    current,
    field_default,
    field_source,
    install_layered,
    pinned_fields,
)
from tests.support.knowledge import broken_manifest_tree
from tests.support.settings import (
    BUCKET_ENV,
    drop_knowledge_from_base,
    settings_override,
)


def test_env_pins_over_an_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_RUNS", "3")
    boot_base()

    install_layered({"worker_runs": 9}, at_boot=True)

    assert current().worker_runs == 3
    assert field_source("worker_runs") == "env"
    assert "worker_runs" in pinned_fields()


def test_settings_override_pins_like_env() -> None:
    settings_override(worker_runs=3)

    install_layered({"worker_runs": 9}, at_boot=False)

    assert current().worker_runs == 3
    assert field_source("worker_runs") == "env"


def test_override_beats_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORKER_RUNS", raising=False)
    boot_base()

    install_layered({"worker_runs": 9}, at_boot=True)

    assert current().worker_runs == 9
    assert field_source("worker_runs") == "override"
    assert field_source("worker_tasks") == "default"


def test_boot_override_is_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    boot_base()
    default = current().log_format

    with caplog.at_level(logging.WARNING):
        install_layered({"log_format": "json", "no_such_field": 1}, at_boot=True)

    assert current().log_format == default
    assert "log_format" in caplog.text
    assert "no_such_field" in caplog.text


def test_out_of_scope_override_is_dropped_at_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODE", "local")
    boot_base()

    install_layered({"redis_url": "redis://localhost:6379/0"}, at_boot=True)

    assert current().redis_url is None


def test_restart_override_applies_at_boot_not_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKER_RUNS", raising=False)
    boot_base()
    install_layered({"worker_runs": 5}, at_boot=True)

    install_layered({"worker_runs": 8, "store_lazy_min_bytes": 4}, at_boot=False)

    assert current().worker_runs == 5
    assert configured_value("worker_runs") == 8
    assert current().store_lazy_min_bytes == 4


def test_failing_override_falls_back_at_boot(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key in ("OIDC_ONLY", "OIDC_ISSUER_URL"):
        monkeypatch.delenv(key, raising=False)
    settings_override(mode="server")

    with caplog.at_level(logging.ERROR):
        install_layered({"oidc_only": True, "worker_runs": 9}, at_boot=True)

    assert current().oidc_only is False
    assert current().worker_runs != 9
    assert "OIDC_ONLY" in caplog.text


def test_failing_override_keeps_the_installed_model_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OIDC_ONLY", raising=False)
    settings_override(mode="server")
    before = install_layered({"worker_runs": 9}, at_boot=True)

    after = install_layered({"oidc_only": True}, at_boot=False)

    assert after is before
    assert current() is before


RESTART_WARNING = "restart the server to apply it"


@pytest.mark.parametrize(
    ("file_at_boot", "direction"), [(False, "switch on"), (True, "switch off")]
)
def test_rebuild_keeps_the_runs_decision_and_warns_when_it_would_flip(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    file_at_boot: bool,
    direction: str,
) -> None:
    backends = tmp_path / "backends.yaml"
    if file_at_boot:
        backends.write_text("backends: []\n")
    settings_override(mode="server", data_dir=str(tmp_path))
    if file_at_boot:
        backends.unlink()
    else:
        backends.write_text("backends: []\n")

    with caplog.at_level(logging.WARNING):
        install_layered({}, at_boot=False)

    assert current().runs_enabled is file_at_boot
    warnings = [r for r in caplog.records if RESTART_WARNING in r.getMessage()]
    assert len(warnings) == 1
    assert direction in warnings[0].getMessage()


def test_rebuild_that_keeps_the_runs_decision_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings_override(mode="server", data_dir=str(tmp_path))

    with caplog.at_level(logging.WARNING):
        install_layered({"worker_runs": 4}, at_boot=False)

    assert current().runs_enabled is False
    assert RESTART_WARNING not in caplog.text


def test_boot_build_takes_the_fresh_runs_decision(tmp_path: Path) -> None:
    settings_override(mode="server", data_dir=str(tmp_path))
    (tmp_path / "backends.yaml").write_text("backends: []\n")

    install_layered({}, at_boot=True)

    assert current().runs_enabled is True


def test_install_overrides_takes_the_fresh_runs_decision(tmp_path: Path) -> None:
    settings_override(mode="server", data_dir=str(tmp_path))
    backends = tmp_path / "other.yaml"
    backends.write_text("backends: []\n")

    settings_override(backends_file=str(backends))

    assert current().runs_enabled is True


def test_broken_manifest_override_falls_back_at_boot(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    drop_knowledge_from_base()
    tree = broken_manifest_tree(tmp_path, "unparseable")

    with caplog.at_level(logging.ERROR):
        installed = install_layered(
            {"knowledge_dir": str(tree), "default_model": "alpha"}, at_boot=True
        )

    assert installed.knowledge_dir != str(tree)
    assert "models/broken/model.yaml" in caplog.text


def test_broken_manifest_override_keeps_the_installed_model_on_rebuild(
    tmp_path: Path,
) -> None:
    drop_knowledge_from_base()
    tree = broken_manifest_tree(tmp_path, "unparseable")
    before = install_layered({"worker_runs": 9}, at_boot=True)

    after = install_layered(
        {"knowledge_dir": str(tree), "default_model": "alpha"}, at_boot=False
    )

    assert after is before
    assert current() is before


def test_invalid_env_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_RUNS", "many")
    with pytest.raises(ValueError, match="worker_runs"):
        boot_base()


def test_build_candidate_includes_restart_and_installs_nothing() -> None:
    before = current()

    candidate = build_candidate({"worker_runs": 6})

    assert candidate.worker_runs == 6
    assert current() is before


def test_build_candidate_propagates_validation_errors() -> None:
    with pytest.raises(ValueError, match="OIDC_ONLY"):
        build_candidate({"oidc_only": True})


def test_field_default_resolves_per_mode() -> None:
    assert field_default("worker_runs", "local") == Settings(mode="local").worker_runs


def test_settings_module_state_is_cleared_by_install() -> None:
    install_layered({"worker_tasks": 2}, at_boot=True)

    settings_module.install(Settings())

    assert settings_module._overrides == {}
    assert settings_module._boot_restart == {}


def test_server_env_fixture_is_importable() -> None:
    assert "STORE_BUCKET_NAME" in BUCKET_ENV


# Settings needs no SMTP on its own, the effective layering is what counts.
_SERVER = {
    "mode": "server",
    "database_url": "postgresql+psycopg2://u:p@localhost:5432/db",
    "redis_url": "redis://localhost:6379/0",
}


def test_env_registration_boots_with_a_stored_smtp_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SMTP_HOST", raising=False)
    settings_override(**_SERVER, auth_registration_enabled=True)

    install_layered({"smtp_host": "mail"}, at_boot=True)

    assert current().smtp_enabled
    assert settings_module.registration_verification_problem(current()) is None


def test_stored_registration_without_smtp_keeps_the_other_overrides(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key in ("SMTP_HOST", "AUTH_REGISTRATION_ENABLED", "WORKER_RUNS"):
        monkeypatch.delenv(key, raising=False)
    settings_override(**_SERVER)

    with caplog.at_level(logging.ERROR):
        install_layered(
            {"auth_registration_enabled": True, "worker_runs": 9}, at_boot=True
        )

    assert current().worker_runs == 9
    assert current().auth_registration_enabled is True
    assert "SMTP_HOST" in caplog.text
