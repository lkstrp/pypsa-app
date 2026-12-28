"""The layered settings build: defaults, stored overrides, then the environment."""

import logging
from pathlib import Path

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import (
    Settings,
    StoredSettingsRefusedError,
    boot_base,
    build_candidate,
    configured_value,
    current,
    dropped_overrides,
    field_default,
    field_source,
    install_layered,
    layers,
    pinned_fields,
)
from tests.support.knowledge import broken_manifest_tree
from tests.support.settings import (
    ONE_BACKEND,
    drop_from_base,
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


def test_stored_oidc_only_without_oidc_refuses_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("PYPSA_APP_AUTH_OIDC_ONLY", "PYPSA_APP_AUTH_OIDC_ISSUER_URL"):
        monkeypatch.delenv(key, raising=False)
    settings_override(mode="server")
    before = current()

    with pytest.raises(StoredSettingsRefusedError) as exc_info:
        install_layered({"auth.oidc_only": True}, at_boot=True)

    message = str(exc_info.value)
    assert "PYPSA_APP_AUTH_OIDC_ONLY" in message
    assert "pypsa-app manage settings unset auth.oidc_only" in message
    assert current() is before


def test_a_refused_boot_logs_the_rows_dropped_before_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings_override(mode="server")
    stored = {
        "auth.oidc_issuer_url": "https://idp.example.org",
        "auth.oidc_client_secret": "x",
        "auth.oidc_only": True,
    }

    with pytest.raises(StoredSettingsRefusedError, match="oidc_only"):
        install_layered(
            stored, at_boot=True, rejected={"auth.oidc_client_id": "not JSON"}
        )

    assert "auth.oidc_client_id: not JSON" in caplog.text


BAD_MODEL = "stored-nope"


@pytest.mark.parametrize("at_boot", [True, False])
def test_one_invalid_value_leaves_the_others_applied(
    at_boot: bool,  # noqa: FBT001
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings_override(mode="server")

    with caplog.at_level(logging.ERROR):
        install_layered(
            {"app.default_model": BAD_MODEL, "store.lazy_min_bytes": 4},
            at_boot=at_boot,
        )

    assert current().store.lazy_min_bytes == 4
    assert current().app.default_model != BAD_MODEL
    assert field_source("app.default_model") == "default"
    assert set(dropped_overrides()) == {"app.default_model"}
    assert "app.default_model" in caplog.text


def test_a_rebuild_keeps_reporting_a_dropped_restart_value() -> None:
    settings_override(mode="server")
    install_layered({"runs.worker_io": 0}, at_boot=True)

    install_layered({"runs.worker_io": 0}, at_boot=False)

    assert set(dropped_overrides()) == {"runs.worker_io"}
    assert field_source("runs.worker_io") == "default"


def test_drop_reasons_and_log_quote_no_value(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYPSA_APP_APP_OSM_TILES_URL", raising=False)
    settings_override(mode="server")
    drop_from_base(
        "app.knowledge_dir",
        "app.default_model",
        "app.osm_tiles_url",
    )
    stored = {
        "app.knowledge_dir": str(tmp_path / "secret-dir"),
        "app.default_model": "secret-model",
        "app.osm_tiles_url": "secret-tiles",
        "runs.worker_kinds": "secret-kind",
    }

    with caplog.at_level(logging.ERROR):
        install_layered(stored, at_boot=True)

    assert set(dropped_overrides()) == set(stored)
    assert "secret" not in caplog.text
    assert "secret" not in str(dict(dropped_overrides()))


def test_independent_bad_values_are_all_dropped() -> None:
    settings_override(mode="server")

    install_layered(
        {
            "app.default_model": BAD_MODEL,
            "runs.worker_io": 0,
            "auth.oidc_client_id": "client",
            "store.lazy_min_bytes": 4,
        },
        at_boot=True,
        rejected={"runs.worker_runs": "not JSON"},
    )

    assert current().store.lazy_min_bytes == 4
    assert current().auth.oidc_client_id is None
    assert set(dropped_overrides()) == {
        "app.default_model",
        "runs.worker_io",
        "auth.oidc_client_id",
        "runs.worker_runs",
    }


def test_a_clean_build_forgets_the_earlier_drops() -> None:
    settings_override(mode="server")
    install_layered({}, at_boot=True, rejected={"store.lazy_min_bytes": "not JSON"})

    install_layered({}, at_boot=False)

    assert not dropped_overrides()


def test_a_rejected_restriction_refuses_boot_unless_repairing() -> None:
    settings_override(mode="server")
    rejected = {"auth.registration_approval": "not JSON"}

    with pytest.raises(StoredSettingsRefusedError, match="registration_approval"):
        install_layered({}, at_boot=True, rejected=rejected)

    install_layered({}, at_boot=True, rejected=rejected, repair=True)
    assert set(dropped_overrides()) == set(rejected)


def test_an_environment_pin_gets_past_a_rejected_row() -> None:
    settings_override(mode="server", auth={"registration_approval": True})

    install_layered(
        {}, at_boot=True, rejected={"auth.registration_approval": "not JSON"}
    )

    assert not dropped_overrides()


def test_stored_open_sign_up_over_an_unconfined_environment_refuses_boot() -> None:
    settings_override(mode="server", runs={"exec_runtime": "unsafe-process"})
    stored = {
        "auth.registration_enabled": True,
        "auth.registration_approval": False,
    }

    with pytest.raises(StoredSettingsRefusedError) as exc_info:
        install_layered(stored, at_boot=True)

    assert "PYPSA_APP_AUTH_REGISTRATION_APPROVAL" in str(exc_info.value)
    assert "PYPSA_APP_RUNS_EXEC_RUNTIME" in str(exc_info.value)

    settings_override(auth={"registration_approval": True})
    install_layered(stored, at_boot=True)
    assert current().auth.registration_enabled is True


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
        backends.write_text(ONE_BACKEND)
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    if file_at_boot:
        backends.unlink()
    else:
        backends.write_text(ONE_BACKEND)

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
    (tmp_path / "backends.yaml").write_text(ONE_BACKEND)

    install_layered({}, at_boot=True)

    assert current().runs_enabled is True


def test_install_overrides_takes_the_fresh_runs_decision(tmp_path: Path) -> None:
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    backends = tmp_path / "other.yaml"
    backends.write_text(ONE_BACKEND)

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


def test_a_refused_override_keeps_the_installed_model_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYPSA_APP_AUTH_OIDC_ONLY", raising=False)
    settings_override(mode="server")
    before = install_layered({"runs.worker_runs": 9}, at_boot=True)

    after = install_layered({"auth.oidc_only": True}, at_boot=False)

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


def test_a_rebuild_does_not_need_the_named_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "named.env"
    env_file.write_text("PYPSA_APP_AGENT_EXEC_TIMEOUT=77\n")
    monkeypatch.setenv("PYPSA_APP_ENV_FILE", str(env_file))
    boot_base()
    env_file.unlink()

    install_layered({"store.lazy_min_bytes": 4}, at_boot=False)

    assert current().agent.exec_timeout == 77
    assert current().store.lazy_min_bytes == 4


def test_build_candidate_propagates_validation_errors() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_OIDC_ONLY"):
        build_candidate({"auth.oidc_only": True}, edited=["auth.oidc_only"])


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
