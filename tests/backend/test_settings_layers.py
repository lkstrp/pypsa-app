"""The layered settings build: defaults, stored overrides, then the environment."""

import logging
from pathlib import Path

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import (
    CREDENTIAL_ENDPOINTS,
    FIELDS,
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
    pinned_by,
    pinned_fields,
    same_endpoint,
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


OPEN_SIGN_UP = {
    "auth.registration_enabled": True,
    "auth.registration_approval": False,
}


def _unconfined_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server base on which stored open sign-up is refused."""
    for key in (
        "PYPSA_APP_AUTH_REGISTRATION_ENABLED",
        "PYPSA_APP_AUTH_REGISTRATION_APPROVAL",
    ):
        monkeypatch.delenv(key, raising=False)
    settings_override(mode="server", runs={"exec_runtime": "unsafe-process"})


def test_a_refused_boot_logs_the_rows_dropped_before_it(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unconfined_base(monkeypatch)

    with pytest.raises(StoredSettingsRefusedError, match="registration_approval"):
        install_layered(
            OPEN_SIGN_UP, at_boot=True, rejected={"runs.worker_runs": "not JSON"}
        )

    assert "runs.worker_runs: not JSON" in caplog.text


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
            "store.lazy_min_bytes": 4,
        },
        at_boot=True,
        rejected={"runs.worker_runs": "not JSON"},
    )

    assert current().store.lazy_min_bytes == 4
    assert set(dropped_overrides()) == {
        "app.default_model",
        "runs.worker_io",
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
    before = current()

    with pytest.raises(StoredSettingsRefusedError) as exc_info:
        install_layered(OPEN_SIGN_UP, at_boot=True)

    message = str(exc_info.value)
    assert "PYPSA_APP_AUTH_REGISTRATION_APPROVAL" in message
    assert "PYPSA_APP_RUNS_EXEC_RUNTIME" in message
    assert "pypsa-app manage settings unset auth.registration_approval" in message
    assert current() is before

    settings_override(auth={"registration_approval": True})
    install_layered(OPEN_SIGN_UP, at_boot=True)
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
    _unconfined_base(monkeypatch)
    before = install_layered({"runs.worker_runs": 9}, at_boot=True)

    after = install_layered(OPEN_SIGN_UP, at_boot=False)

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


def test_build_candidate_propagates_validation_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _unconfined_base(monkeypatch)
    with pytest.raises(ValueError, match="PYPSA_APP_AUTH_REGISTRATION_APPROVAL"):
        build_candidate(OPEN_SIGN_UP, edited=list(OPEN_SIGN_UP))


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


_KEY = "agent.llm_api_key"
_URL = "agent.llm_base_url"
_DEFAULT_URL = "https://openrouter.ai/api/v1"


@pytest.mark.parametrize("at_boot", [True, False], ids=["boot", "reload"])
def test_an_environment_key_locks_the_base_url(
    *, at_boot: bool, caplog: pytest.LogCaptureFixture
) -> None:
    settings_override(agent={"llm_api_key": "sk-env"})

    with caplog.at_level(logging.WARNING):
        install_layered({_URL: "https://other.test/v1"}, at_boot=at_boot)

    assert current().agent.llm_base_url == _DEFAULT_URL
    assert field_source(_URL) == "default"
    assert _URL in pinned_fields()
    assert pinned_by(_URL) == _KEY
    assert pinned_by(_KEY) == _KEY
    assert "locked while PYPSA_APP_AGENT_LLM_API_KEY is set in the environment" in (
        caplog.text
    )
    assert "other.test" not in caplog.text
    assert "sk-env" not in caplog.text


def test_an_ignored_base_url_stays_out_of_a_candidate() -> None:
    settings_override(agent={"llm_api_key": "sk-env"})

    # Plain http, which a kept row would be refused for.
    candidate = build_candidate(
        {_URL: "http://other.test/v1", "runs.worker_runs": 6},
        edited=["runs.worker_runs"],
    )

    assert candidate.agent.llm_base_url == _DEFAULT_URL
    assert candidate.runs.worker_runs == 6


def test_an_environment_smtp_password_locks_the_whole_address() -> None:
    settings_override(**_SERVER, auth={"smtp_password": "pw"})

    install_layered(
        {
            "auth.smtp_host": "mail.test",
            "auth.smtp_port": 2525,
            "auth.smtp_use_tls": False,
            "auth.smtp_from_address": "a@b.test",
        },
        at_boot=True,
    )

    auth = current().auth
    assert (auth.smtp_host, auth.smtp_port, auth.smtp_use_tls) == (None, 587, True)
    assert auth.smtp_from_address == "a@b.test"


def test_an_environment_exec_host_secret_locks_its_restart_url() -> None:
    settings_override(**_SERVER)
    install_layered({"runs.exec_host_url": "http://a.test:8000"}, at_boot=True)
    settings_override(runs={"exec_host_secret": "s" * 16})

    install_layered({"runs.exec_host_url": "http://a.test:8000"}, at_boot=False)

    assert current().runs.exec_host_url is None


@pytest.mark.parametrize("blank", [None, "", " \n"], ids=["none", "empty", "space"])
def test_a_blank_credential_locks_nothing(blank: str | None) -> None:
    settings_override(agent={"llm_api_key": blank})

    install_layered({_URL: "https://other.test/v1"}, at_boot=True)

    assert current().agent.llm_base_url == "https://other.test/v1"
    assert pinned_by(_URL) is None


def test_a_stored_key_is_dropped_over_an_environment_http_url() -> None:
    settings_override(agent={"llm_base_url": "http://llm.lan/v1"})

    install_layered({_KEY: "sk-stored"}, at_boot=True)

    assert current().agent.llm_base_url == "http://llm.lan/v1"
    assert current().agent.llm_api_key is None
    assert set(dropped_overrides()) == {_KEY}


def test_a_stored_http_pair_loses_the_key_and_keeps_the_url() -> None:
    install_layered({_KEY: "sk-stored", _URL: "http://llm.lan/v1"}, at_boot=True)

    assert current().agent.llm_base_url == "http://llm.lan/v1"
    assert current().agent.llm_api_key is None


def test_every_credential_names_its_endpoint_fields() -> None:
    assert dict(CREDENTIAL_ENDPOINTS) == {
        "agent.llm_api_key": ("agent.llm_base_url",),
        "auth.smtp_password": (
            "auth.smtp_host",
            "auth.smtp_port",
            "auth.smtp_use_tls",
        ),
        "runs.exec_host_secret": ("runs.exec_host_url",),
    }
    for secret, endpoints in CREDENTIAL_ENDPOINTS.items():
        assert FIELDS[secret].secret
        for name in endpoints:
            assert not FIELDS[name].secret
            assert FIELDS[name].editable == FIELDS[secret].editable


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("https://a.test/v1", " https://a.test/v1// ", True),
        (None, " ", True),
        (587, 587, True),
        ("https://a.test/v1", "https://a.test/v2", False),
        ("https://a.test", "http://a.test", False),
        (None, "https://a.test", False),
        (True, False, False),
    ],
)
def test_same_endpoint(a: object, b: object, *, same: bool) -> None:
    assert same_endpoint(a, b) is same
