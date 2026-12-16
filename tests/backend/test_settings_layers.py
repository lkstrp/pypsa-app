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
    layers,
    pinned_fields,
)
from tests.support.knowledge import broken_manifest_tree
from tests.support.settings import (
    BUCKET_ENV,
    drop_knowledge_from_base,
    settings_override,
)


def test_env_pins_over_an_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYPSA_APP_RUNS_WORKER_RUNS", "3")
    boot_base()

    install_layered({"runs.worker_runs": 9}, at_boot=True)

    assert current().runs.worker_runs == 3
    assert field_source("runs.worker_runs") == "env"
    assert "runs.worker_runs" in pinned_fields()


def test_settings_override_pins_like_env() -> None:
    settings_override(runs={"worker_runs": 3})

    install_layered({"runs.worker_runs": 9}, at_boot=False)

    assert current().runs.worker_runs == 3
    assert field_source("runs.worker_runs") == "env"


def test_override_beats_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYPSA_APP_RUNS_WORKER_RUNS", raising=False)
    boot_base()

    install_layered({"runs.worker_runs": 9}, at_boot=True)

    assert current().runs.worker_runs == 9
    assert field_source("runs.worker_runs") == "override"
    assert field_source("runs.worker_tasks") == "default"


def test_boot_override_is_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("PYPSA_APP_INFRA_LOG_FORMAT", raising=False)
    boot_base()
    default = current().infra.log_format

    with caplog.at_level(logging.WARNING):
        install_layered({"infra.log_format": "json", "no_such_field": 1}, at_boot=True)

    assert current().infra.log_format == default
    assert "infra.log_format" in caplog.text
    assert "no_such_field" in caplog.text


def test_out_of_scope_override_is_dropped_at_boot(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PYPSA_APP_MODE", "local")
    boot_base()

    with caplog.at_level(logging.WARNING):
        install_layered({"infra.redis_url": "redis://localhost:6379/0"}, at_boot=True)

    assert current().infra.redis_url is None
    assert "infra.redis_url: not valid in local mode" in caplog.text


def test_restart_override_applies_at_boot_not_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYPSA_APP_RUNS_WORKER_RUNS", raising=False)
    boot_base()
    install_layered({"runs.worker_runs": 5}, at_boot=True)

    install_layered({"runs.worker_runs": 8, "store.lazy_min_bytes": 4}, at_boot=False)

    assert current().runs.worker_runs == 5
    assert configured_value("runs.worker_runs") == 8
    assert current().store.lazy_min_bytes == 4


def test_failing_override_falls_back_at_boot(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key in ("PYPSA_APP_AUTH_OIDC_ONLY", "PYPSA_APP_AUTH_OIDC_ISSUER_URL"):
        monkeypatch.delenv(key, raising=False)
    settings_override(mode="server")

    with caplog.at_level(logging.ERROR):
        install_layered({"auth.oidc_only": True, "runs.worker_runs": 9}, at_boot=True)

    assert current().auth.oidc_only is False
    assert current().runs.worker_runs != 9
    assert "PYPSA_APP_AUTH_OIDC_ONLY" in caplog.text


def test_failing_override_keeps_the_installed_model_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYPSA_APP_AUTH_OIDC_ONLY", raising=False)
    settings_override(mode="server")
    before = install_layered({"runs.worker_runs": 9}, at_boot=True)

    after = install_layered({"auth.oidc_only": True}, at_boot=False)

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
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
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
    settings_override(mode="server", app={"data_dir": str(tmp_path)})

    with caplog.at_level(logging.WARNING):
        install_layered({"runs.worker_runs": 4}, at_boot=False)

    assert current().runs_enabled is False
    assert RESTART_WARNING not in caplog.text


def test_boot_build_takes_the_fresh_runs_decision(tmp_path: Path) -> None:
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    (tmp_path / "backends.yaml").write_text("backends: []\n")

    install_layered({}, at_boot=True)

    assert current().runs_enabled is True


def test_install_overrides_takes_the_fresh_runs_decision(tmp_path: Path) -> None:
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    backends = tmp_path / "other.yaml"
    backends.write_text("backends: []\n")

    settings_override(runs={"backends_file": str(backends)})

    assert current().runs_enabled is True


def test_broken_manifest_override_falls_back_at_boot(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    drop_knowledge_from_base()
    tree = broken_manifest_tree(tmp_path, "unparseable")

    with caplog.at_level(logging.ERROR):
        installed = install_layered(
            {"app.knowledge_dir": str(tree), "app.default_model": "alpha"}, at_boot=True
        )

    assert installed.app.knowledge_dir != str(tree)
    assert "models/broken/model.yaml" in caplog.text


def test_broken_manifest_override_keeps_the_installed_model_on_rebuild(
    tmp_path: Path,
) -> None:
    drop_knowledge_from_base()
    tree = broken_manifest_tree(tmp_path, "unparseable")
    before = install_layered({"runs.worker_runs": 9}, at_boot=True)

    after = install_layered(
        {"app.knowledge_dir": str(tree), "app.default_model": "alpha"}, at_boot=False
    )

    assert after is before
    assert current() is before


def test_invalid_env_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYPSA_APP_RUNS_WORKER_RUNS", "many")
    with pytest.raises(ValueError, match=r"runs\.worker_runs"):
        boot_base()


def test_build_candidate_includes_restart_and_installs_nothing() -> None:
    before = current()

    candidate = build_candidate({"runs.worker_runs": 6})

    assert candidate.runs.worker_runs == 6
    assert current() is before


def test_build_candidate_propagates_validation_errors() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ONLY"):
        build_candidate({"auth.oidc_only": True})


def test_field_default_resolves_per_mode() -> None:
    assert (
        field_default("runs.worker_runs", "local")
        == Settings(mode="local").runs.worker_runs
    )


def test_settings_module_state_is_cleared_by_install() -> None:
    install_layered({"runs.worker_tasks": 2}, at_boot=True)

    settings_module.install(Settings())

    assert layers._overrides == {}
    assert layers._boot_restart == {}


def test_server_env_fixture_is_importable() -> None:
    assert "PYPSA_APP_STORE_BUCKET_NAME" in BUCKET_ENV


# Settings needs no SMTP on its own, the effective layering is what counts.
_SERVER = {
    "mode": "server",
    "infra": {
        "database_url": "postgresql+psycopg2://u:p@localhost:5432/db",
        "redis_url": "redis://localhost:6379/0",
    },
}


def test_env_registration_boots_with_a_stored_smtp_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYPSA_APP_AUTH_SMTP_HOST", raising=False)
    settings_override(**_SERVER, auth={"registration_enabled": True})

    install_layered({"auth.smtp_host": "mail"}, at_boot=True)

    assert current().smtp_enabled
    assert settings_module.registration_verification_problem(current()) is None


def test_stored_registration_without_smtp_keeps_the_other_overrides(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key in (
        "PYPSA_APP_AUTH_SMTP_HOST",
        "PYPSA_APP_AUTH_REGISTRATION_ENABLED",
        "PYPSA_APP_RUNS_WORKER_RUNS",
    ):
        monkeypatch.delenv(key, raising=False)
    settings_override(**_SERVER)

    with caplog.at_level(logging.ERROR):
        install_layered(
            {"auth.registration_enabled": True, "runs.worker_runs": 9}, at_boot=True
        )

    assert current().runs.worker_runs == 9
    assert current().auth.registration_enabled is True
    assert "PYPSA_APP_AUTH_SMTP_HOST" in caplog.text
