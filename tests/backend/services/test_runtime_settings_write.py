"""The settings write service: layered values, refusals, storage and the view."""

import json
import logging
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentModel, RuntimeSetting
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.settings import settings
from tests.support.knowledge import broken_manifest_tree
from tests.support.settings import drop_knowledge_from_base, settings_override

ACTOR = "tester"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


def _rows(db: Session) -> dict[str, str]:
    return {r.key: r.value for r in db.query(RuntimeSetting).all()}


def test_a_stored_value_wins_until_it_is_unset_or_the_default(db: Session) -> None:
    name = "store.lazy_min_bytes"
    default = settings_module.field_default(name, "server")

    report = runtime_settings.write(db, {name: 99, "runs.worker_runs": 3}, actor=ACTOR)

    assert report.changed == {name: "live", "runs.worker_runs": "restart"}
    assert settings.store.lazy_min_bytes == 99
    assert json.loads(_rows(db)[name]) == 99
    assert db.get(RuntimeSetting, name).updated_by == ACTOR

    runtime_settings.unset(db, "runs.worker_runs", actor=ACTOR)
    assert set(_rows(db)) == {name}
    runtime_settings.unset(db, name, actor=ACTOR)
    assert _rows(db) == {}
    assert settings.store.lazy_min_bytes == default

    runtime_settings.write(db, {name: 99}, actor=ACTOR)
    runtime_settings.write(db, {name: default}, actor=ACTOR)
    assert _rows(db) == {}
    assert settings.store.lazy_min_bytes == default


def test_env_pins_over_an_override_and_refuses_the_write(db: Session) -> None:
    settings_override(store={"lazy_min_bytes": 11})

    with pytest.raises(
        UnprocessableError,
        match=r"store\.lazy_min_bytes: pinned by the environment "
        r"\(PYPSA_APP_STORE_LAZY_MIN_BYTES\)",
    ):
        runtime_settings.write(db, {"store.lazy_min_bytes": 99}, actor=ACTOR)

    assert settings.store.lazy_min_bytes == 11
    assert _rows(db) == {}


def test_stored_override_is_ignored_under_a_pin(db: Session) -> None:
    runtime_settings.write(db, {"store.lazy_min_bytes": 99}, actor=ACTOR)
    settings_override(store={"lazy_min_bytes": 11})

    runtime_settings.reload(db)

    assert settings.store.lazy_min_bytes == 11


def test_unset_deletes_a_row_under_an_old_flat_key(db: Session) -> None:
    db.add(RuntimeSetting(key="store_lazy_min_bytes", value="99"))
    db.commit()

    report = runtime_settings.unset(db, "store_lazy_min_bytes", actor=ACTOR)

    assert report.changed == {}
    assert _rows(db) == {}


def test_unset_refuses_an_unknown_name_without_a_row(db: Session) -> None:
    with pytest.raises(UnprocessableError, match="nope: unknown setting"):
        runtime_settings.unset(db, "nope", actor=ACTOR)


def test_a_refused_write_names_its_field_and_stores_nothing(db: Session) -> None:
    settings_override(
        auth={"registration_enabled": True, "registration_verify_email": False},
        runs={"exec_runtime": "unsafe-process"},
    )
    before = settings.model_dump()
    approval = "auth.registration_approval"

    for edits, field, reason in (
        ({"runs.worker_runs": "many"}, "runs.worker_runs", "integer"),
        (
            {"store.lazy_min_bytes": 8, "runs.worker_runs": "many"},
            "runs.worker_runs",
            "integer",
        ),
        ({"mode": "server"}, "mode", "set only by the environment at startup"),
        ({"nope": 1}, "nope", "unknown setting"),
        ({"store_lazy_min_bytes": 1}, "store_lazy_min_bytes", "unknown setting"),
        ({approval: False}, approval, "PYPSA_APP_AUTH_REGISTRATION_APPROVAL=false"),
        (
            {"app.upstream_url": "http://up.example"},
            "app.upstream_url",
            "not valid in server mode",
        ),
    ):
        with pytest.raises(UnprocessableError) as exc:
            runtime_settings.write(db, edits, actor=ACTOR)

        assert exc.value.detail.startswith(f"{field}: ")
        assert reason in exc.value.detail
        assert _rows(db) == {}
        assert settings.model_dump() == before


def test_a_knowledge_dir_with_a_broken_manifest_is_refused(
    db: Session, tmp_path: Path
) -> None:
    drop_knowledge_from_base()
    tree = broken_manifest_tree(tmp_path, "unparseable")
    before = settings.model_dump()

    with pytest.raises(UnprocessableError) as exc:
        runtime_settings.write(
            db,
            {"app.knowledge_dir": str(tree), "app.default_model": "alpha"},
            actor=ACTOR,
        )

    assert exc.value.detail.startswith("app.knowledge_dir: ")
    assert "models/broken/model.yaml" in exc.value.detail
    assert _rows(db) == {}
    assert settings.model_dump() == before


def test_list_dict_and_int_round_trip(db: Session) -> None:
    rates = {"cluster-a": 1.5, "cluster-b": 2.0}
    runtime_settings.write(
        db,
        {"billing.backend_core_hour_rates": rates, "store.lazy_min_bytes": 123},
        actor=ACTOR,
    )

    loaded = runtime_settings.load_overrides(db).values
    assert loaded == {
        "billing.backend_core_hour_rates": rates,
        "store.lazy_min_bytes": 123,
    }
    runtime_settings.reload(db)
    assert settings.billing.backend_core_hour_rates == rates
    assert settings.store.lazy_min_bytes == 123


def test_audit_record_has_actor_and_field_but_no_value(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        runtime_settings.write(db, {"agent.llm_api_key": "sk-secret-1"}, actor=ACTOR)
        runtime_settings.unset(db, "agent.llm_api_key", actor=ACTOR)

    records = [r for r in caplog.records if r.name == AUDIT_LOGGER]
    assert [r.event for r in records] == ["settings.set", "settings.unset"]
    assert records[0].actor == ACTOR
    assert records[0].field == "agent.llm_api_key"
    assert records[0].editable == "live"
    assert "sk-secret-1" not in caplog.text


def test_a_new_base_url_drops_the_catalogue_and_its_tier_map(db: Session) -> None:
    db.add(AgentModel(id="m1"))
    db.commit()
    runtime_settings.write(db, {"agent.model_tiers": {"standard": "m1"}}, actor=ACTOR)
    other = "http://other.example/v1"

    runtime_settings.write(db, {"agent.llm_base_url": other}, actor=ACTOR)

    assert db.query(AgentModel).count() == 0
    assert settings.agent.llm_base_url == other
    assert "agent.model_tiers" not in _rows(db)
    assert settings.agent.model_tiers == {}


def test_a_tier_map_outside_the_catalogue_is_refused_and_stores_nothing(
    db: Session,
) -> None:
    db.add(AgentModel(id="m1"))
    db.commit()

    with pytest.raises(
        UnprocessableError, match=r"agent\.model_tiers: tier standard maps to nope"
    ):
        runtime_settings.write(
            db,
            {"store.lazy_min_bytes": 99, "agent.model_tiers": {"standard": "nope"}},
            actor=ACTOR,
        )

    assert _rows(db) == {}
    assert settings.agent.model_tiers == {}


def test_load_overrides_skips_bad_rows(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    db.add_all(
        [
            RuntimeSetting(key="store.lazy_min_bytes", value="42"),
            RuntimeSetting(key="mode", value='"server"'),
            RuntimeSetting(key="store_lazy_min_bytes", value="99"),
            RuntimeSetting(key="agent.subagent_models", value='{"a": "m"}'),
            RuntimeSetting(key="runs.worker_runs", value="{not json"),
        ]
    )
    db.commit()

    with caplog.at_level(logging.WARNING):
        loaded = runtime_settings.load_overrides(db)

    assert "store_lazy_min_bytes: unknown setting" in caplog.text
    assert "agent.subagent_models: unknown setting" in caplog.text
    assert loaded.values == {"store.lazy_min_bytes": 42}
    assert loaded.rejected == {"runs.worker_runs": "not JSON"}


def test_describe_reports_every_field(db: Session) -> None:
    settings_override(runs={"worker_runs": 2})
    runtime_settings.write(
        db, {"store.lazy_min_bytes": 99, "runs.worker_tasks": 5}, actor=ACTOR
    )

    views = {v.name: v for v in runtime_settings.describe()}

    assert list(views) == [
        n
        for n in settings_module.FIELDS
        if n not in settings_module.out_of_scope_fields("server")
    ]
    ttl = views["store.lazy_min_bytes"]
    assert (ttl.value, ttl.source, ttl.editable, ttl.pinned) == (
        99,
        "override",
        "live",
        False,
    )
    assert ttl.default == settings_module.field_default(
        "store.lazy_min_bytes", "server"
    )
    assert ttl.scope == "both"
    runs = views["runs.worker_runs"]
    assert (runs.source, runs.pinned, runs.editable) == ("env", True, "restart")
    assert views["mode"].editable == "boot"
    tasks = views["runs.worker_tasks"]
    assert (tasks.source, tasks.pending_restart) == ("override", True)
    assert views["store.lazy_min_bytes"].pending_restart is False


def test_describe_carries_the_field_metadata(db: Session) -> None:
    views = {v.name: v for v in runtime_settings.describe()}

    key = views["agent.llm_api_key"]
    assert (key.control, key.secret, key.nullable) == ("secret", True, True)
    assert key.env_var == "PYPSA_APP_AGENT_LLM_API_KEY"
    assert key.label == "LLM API key"
    assert (key.category, key.description) == ("Agent", settings_description(key.name))
    assert views["mode"].options == ("local", "server")


def settings_description(name: str) -> str:
    return settings_module.FIELDS[name].info.description or ""


def test_describe_drops_fields_outside_the_mode_scope(db: Session) -> None:
    assert "app.upstream_url" not in {v.name for v in runtime_settings.describe()}
    # The autouse `_process_state` fixture reinstalls the test's settings after.
    settings_module.install(
        settings_module.current().model_copy(update={"mode": "local"})
    )
    assert "app.upstream_url" in {v.name for v in runtime_settings.describe()}
    assert "app.cors_origins" not in {v.name for v in runtime_settings.describe()}


def _pending(name: str) -> bool:
    return {v.name: v for v in runtime_settings.describe()}[name].pending_restart


def test_resetting_a_restart_override_held_at_boot_is_pending(db: Session) -> None:
    runtime_settings.write(db, {"runs.worker_tasks": 5}, actor=ACTOR)
    runtime_settings.reload(db, at_boot=True)
    assert not _pending("runs.worker_tasks")

    runtime_settings.unset(db, "runs.worker_tasks", actor=ACTOR)

    assert _pending("runs.worker_tasks")


@pytest.mark.parametrize(
    "field",
    [
        "store.bucket_endpoint",
        "store.bucket_name",
        "store.bucket_access_key_id",
        "store.bucket_secret_access_key",
    ],
)
def test_bucket_client_settings_need_a_restart(field: str) -> None:
    # The bucket client and the store router are built once per process.
    assert settings_module.FIELD_EDITABLE[field] == "restart"


def test_an_out_of_range_row_is_skipped_and_the_rest_apply(db: Session, caplog) -> None:
    db.add(RuntimeSetting(key="runs.max_duration", value="30"))
    db.add(RuntimeSetting(key="store.lazy_min_bytes", value="99"))
    db.commit()

    with caplog.at_level(logging.WARNING):
        runtime_settings.reload(db, at_boot=True)

    assert "runs.max_duration" in caplog.text
    assert settings.store.lazy_min_bytes == 99
    assert settings.runs.max_duration != 30


def test_an_out_of_range_row_does_not_block_other_edits(db: Session) -> None:
    db.add(RuntimeSetting(key="auth.smtp_port", value="70000"))
    db.commit()

    runtime_settings.write(db, {"store.lazy_min_bytes": 99}, actor=ACTOR)

    assert settings.store.lazy_min_bytes == 99


_OPEN_SIGN_UP = {
    "auth.registration_enabled": True,
    "auth.registration_approval": False,
    "auth.registration_verify_email": False,
}


def test_an_old_bad_row_does_not_block_an_unrelated_edit(db: Session) -> None:
    db.add(RuntimeSetting(key="app.default_model", value='"nope"'))
    db.commit()

    runtime_settings.write(db, {"store.lazy_min_bytes": 99}, actor=ACTOR)

    assert settings.store.lazy_min_bytes == 99
    assert "app.default_model" in _rows(db)


def test_open_sign_up_is_refused_from_the_approval_side(db: Session) -> None:
    settings_override(runs={"exec_runtime": "unsafe-process"})

    with pytest.raises(UnprocessableError, match="PYPSA_APP_RUNS_EXEC_RUNTIME"):
        runtime_settings.write(db, _OPEN_SIGN_UP, actor=ACTOR)

    assert _rows(db) == {}


def test_open_sign_up_is_refused_from_the_runtime_side(db: Session) -> None:
    runtime_settings.write(db, _OPEN_SIGN_UP, actor=ACTOR)

    with pytest.raises(UnprocessableError, match="PYPSA_APP_RUNS_EXEC_RUNTIME"):
        runtime_settings.write(db, {"runs.exec_runtime": "unsafe-process"}, actor=ACTOR)

    assert "runs.exec_runtime" not in _rows(db)


def test_open_sign_up_waits_for_a_pending_runtime_restart(db: Session) -> None:
    db.add(RuntimeSetting(key="runs.exec_runtime", value='"unsafe-process"'))
    db.commit()
    runtime_settings.reload(db, at_boot=True)
    runtime_settings.write(db, {"runs.exec_runtime": "microvm"}, actor=ACTOR)

    with pytest.raises(
        UnprocessableError, match="takes effect after a restart, restart first"
    ):
        runtime_settings.write(db, _OPEN_SIGN_UP, actor=ACTOR)

    assert set(_rows(db)) == {"runs.exec_runtime"}
