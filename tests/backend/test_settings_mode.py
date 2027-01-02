"""MODE field and the local/server validity matrix."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pypsa_app.backend.boot import check_server_infrastructure
from pypsa_app.backend.settings import (
    FIELD_RESTRICTS,
    FIELD_SCOPES,
    Settings,
    explicit,
    out_of_scope_fields,
    runs_enabled_for,
)
from pypsa_app.backend.settings.common import FILE_HOST_DEFAULT_PORT
from tests.support.knowledge import FIXTURE_TREE, broken_manifest_tree
from tests.support.settings import BUCKET_SETTINGS, ONE_BACKEND, merged

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://:pw@localhost:6379/0"

EXPECTED_SERVER_ONLY = {
    "auth.registration_enabled",
    "auth.registration_verify_email",
    "auth.registration_approval",
    "auth.session_ttl",
    "infra.database_url",
    "infra.db_reset_on_drift",
    "store.app_url",
    "app.cors_origins",
    "app.projects_root",
    "app.templates_dir",
    "networks.max_upload_size_mb",
    "runs.sync_interval",
    "runs.exec_runtime",
    "runs.local_enabled",
    "runs.exec_host_url",
    "runs.exec_host_secret",
    "store.bucket_endpoint",
    "store.bucket_name",
    "store.bucket_access_key_id",
    "store.bucket_secret_access_key",
    "store.bucket_region",
    "store.presign_seconds",
    "store.part_size",
    "store.max_blob_bytes",
    "store.retention_runs",
    "store.retention_days",
    "store.cache_cap_bytes",
    "store.gc_grace_seconds",
    "store.gc_interval_seconds",
    "store.site_cap_bytes",
    "store.site_idle_days",
    "store.sweep_interval_seconds",
    "runs.token_grace",
    "infra.redis_url",
    "infra.chart_cache_ttl",
    "infra.ratelimit_enabled",
    "infra.ratelimit_default",
    "infra.ratelimit_login",
    "infra.ratelimit_expensive",
    "infra.ratelimit_feedback",
    "infra.trust_cloudflare_ip",
    "auth.smtp_host",
    "auth.smtp_port",
    "auth.smtp_username",
    "auth.smtp_password",
    "auth.smtp_use_tls",
    "auth.smtp_from_address",
    "infra.sentry_dsn",
    "infra.sentry_environment",
    "infra.feedback_staff",
    "auth.sharing_instance_visible_enabled",
    "billing.enabled",
    "billing.default_monthly_credit",
    "billing.signup_credit",
}


def server_kwargs(**domains: Any) -> dict[str, Any]:
    """A full, valid set of server-mode settings, domains given as dicts."""
    base = {
        "mode": "server",
        "infra": {"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
    }
    return merged(BUCKET_SETTINGS, base, domains)


def _without(kwargs: dict[str, Any], domain: str, field: str) -> dict[str, Any]:
    kwargs[domain] = {k: v for k, v in kwargs[domain].items() if k != field}
    return kwargs


def test_out_of_scope_fields_match_the_markers() -> None:
    assert out_of_scope_fields("local") == EXPECTED_SERVER_ONLY
    assert out_of_scope_fields("local") == {
        n for n, scope in FIELD_SCOPES.items() if scope == "server"
    }
    assert out_of_scope_fields("server") == {
        n for n, scope in FIELD_SCOPES.items() if scope == "local"
    }


def test_server_field_under_local_names_the_field_and_mode() -> None:
    with pytest.raises(
        ValueError,
        match=r"PYPSA_APP_INFRA_REDIS_URL is a server-mode.*PYPSA_APP_MODE=local",
    ):
        Settings(infra={"redis_url": REDIS_URL})


def test_local_field_under_server_names_the_field_and_mode() -> None:
    with pytest.raises(
        ValueError,
        match=r"PYPSA_APP_APP_UPSTREAM_URL is a local-mode.*PYPSA_APP_MODE=server",
    ):
        Settings(**server_kwargs(app={"upstream_url": "https://example.org"}))


@pytest.mark.parametrize(
    "url", [POSTGRES_URL, "sqlite:////tmp/explicit.db"], ids=["postgres", "sqlite"]
)
def test_explicit_database_url_in_local_is_rejected(url: str) -> None:
    """database_url is server-only, so any explicit value is rejected in local."""
    with pytest.raises(ValueError, match=r"INFRA_DATABASE_URL.*MODE=local"):
        Settings(infra={"database_url": url})


def test_full_valid_server_settings_construct() -> None:
    s = Settings(**server_kwargs())
    assert s.mode == "server"
    assert s.is_local is False


@pytest.mark.parametrize(
    ("drop", "match"),
    [
        ("database_url", "DATABASE_URL.*MODE=server"),
        ("redis_url", "REDIS_URL.*MODE=server"),
    ],
    ids=["no-postgres", "no-redis"],
)
def test_each_server_requirement_missing_fails(drop: str, match: str) -> None:
    settings = Settings(**_without(server_kwargs(), "infra", drop))
    with pytest.raises(RuntimeError, match=match):
        check_server_infrastructure(settings)


@pytest.mark.parametrize(
    "url",
    [
        "redis://:hunter2@redis:6379/0",
        "redis://user:hunter2@redis:6379/0",
        "redis://redis:6379/0?password=hunter2",
    ],
    ids=["userinfo", "user-and-password", "query"],
)
def test_a_redis_url_with_a_password_passes(url: str) -> None:
    check_server_infrastructure(Settings(**server_kwargs(infra={"redis_url": url})))


@pytest.mark.parametrize(
    "url",
    [
        "redis://secret-host:6379/0",
        "redis://:@secret-host:6379/0",
        "redis://secret-user@secret-host:6379/0",
        "redis://secret-host:6379/0?password=",
    ],
    ids=["none", "empty", "user-alone", "empty-query"],
)
def test_a_redis_url_without_a_password_is_refused(url: str) -> None:
    settings = Settings(**server_kwargs(infra={"redis_url": url}))
    with pytest.raises(
        RuntimeError, match=r"PYPSA_APP_INFRA_REDIS_URL.*PYPSA_APP_MODE=server"
    ) as exc_info:
        check_server_infrastructure(settings)
    assert "secret" not in str(exc_info.value)


def test_an_unparsable_redis_url_is_refused_without_quoting_it() -> None:
    url = "redis://:hunter2/x@redis:6379/0"
    settings = Settings(**server_kwargs(infra={"redis_url": url}))
    with pytest.raises(RuntimeError, match="PYPSA_APP_INFRA_REDIS_URL") as exc_info:
        check_server_infrastructure(settings)
    assert "hunter2" not in str(exc_info.value)
    assert exc_info.value.__suppress_context__


def test_local_mode_needs_no_redis_password() -> None:
    check_server_infrastructure(Settings())


def test_run_lifecycle_cap_has_the_specified_default() -> None:
    s = Settings()
    assert s.runs.max_duration == 259200


def test_database_url_still_required_postgres_in_server() -> None:
    settings = Settings(**server_kwargs(infra={"database_url": "sqlite:////tmp/x.db"}))
    with pytest.raises(RuntimeError, match="DATABASE_URL must be a postgresql URL"):
        check_server_infrastructure(settings)


def test_local_mode_with_only_data_dir_resolves_db_path_under_it(
    tmp_path: Path,
) -> None:
    s = Settings(app={"data_dir": str(tmp_path)})
    assert s.infra.database_url == f"sqlite:///{s.data_dir_path}/pypsa-app.db"
    assert "infra.database_url" not in explicit(s)
    assert s.mode == "local"


def test_scratch_path_sits_under_data_dir(tmp_path: Path) -> None:
    s = Settings(app={"data_dir": str(tmp_path)})
    assert s.scratch_path == s.data_dir_path / "scratch"


@pytest.mark.parametrize("prop", ["auth_enabled", "ratelimit_active"])
def test_mode_gated_flags_track_mode(prop: str) -> None:
    assert getattr(Settings(), prop) is False
    assert getattr(Settings(**server_kwargs()), prop) is True


def test_default_model_constructs_in_both_modes() -> None:
    assert Settings().app.default_model == "pypsa-eur"
    assert Settings(**server_kwargs()).app.default_model == "pypsa-eur"


def test_default_model_takes_a_known_registry_id() -> None:
    assert Settings(app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"})


def test_default_model_refuses_an_unknown_id_listing_the_known_ones() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_APP_DEFAULT_MODEL") as exc_info:
        Settings(app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "nonsense"})
    assert "alpha" in str(exc_info.value)


@pytest.mark.parametrize(
    ("kind", "manifest", "reason"),
    [
        ("unparseable", "models/broken/model.yaml", "invalid model manifest"),
        ("mismatch", "models/gamma/model.yaml", "has id 'alpha', expected 'gamma'"),
    ],
)
def test_default_model_refuses_a_tree_with_a_broken_manifest(
    tmp_path: Path, kind: str, manifest: str, reason: str
) -> None:
    tree = broken_manifest_tree(tmp_path, kind)
    with pytest.raises(ValidationError) as exc_info:
        Settings(app={"knowledge_dir": str(tree), "default_model": "alpha"})
    assert manifest in str(exc_info.value)
    assert reason in str(exc_info.value)


def test_a_knowledge_dir_without_a_registry_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_APP_KNOWLEDGE_DIR"):
        Settings(app={"knowledge_dir": str(tmp_path)})


@pytest.mark.parametrize("url", ["ftp://tiles.example", "https://"])
def test_a_bad_osm_tiles_url_is_refused(url: str) -> None:
    with pytest.raises(ValidationError, match="PYPSA_APP_APP_OSM_TILES_URL"):
        Settings(app={"osm_tiles_url": url})


@pytest.mark.parametrize(
    ("env", "cap"), [(None, 2147483648), ("none", None), ("None", None)]
)
def test_the_tile_cache_cap_from_the_env(
    monkeypatch: pytest.MonkeyPatch, env: str | None, cap: int | None
) -> None:
    name = "PYPSA_APP_APP_OSM_TILES_CACHE_CAP_BYTES"
    monkeypatch.delenv(name, raising=False)
    if env is not None:
        monkeypatch.setenv(name, env)
    assert Settings().app.osm_tiles_cache_cap_bytes == cap


EXEC_HOST = {"exec_host_url": "http://exec-host:8000", "exec_host_secret": "s" * 16}


def _exec(runtime: str, **extra: Any) -> dict[str, Any]:
    return server_kwargs(runs={"exec_runtime": runtime, **extra})


def test_exec_runtime_resolves_per_mode_and_explicit_wins() -> None:
    """Explicit `runs.exec_runtime` applies in server mode only."""
    assert Settings().runs.exec_runtime == "disabled"
    assert Settings().exec_active is True
    assert Settings().resolved_exec_runtime == "unsafe-process"
    assert Settings(**server_kwargs()).exec_active is False
    assert Settings(**server_kwargs()).resolved_exec_runtime == "disabled"
    assert Settings(**_exec("disabled", **EXEC_HOST)).exec_active is False
    assert Settings(**_exec("unsafe-process", **EXEC_HOST)).exec_active is True
    assert Settings(**_exec("microvm", **EXEC_HOST)).exec_active is True


def test_exec_runtime_rejects_gvisor() -> None:
    with pytest.raises(ValidationError):
        Settings(**_exec("gvisor", **EXEC_HOST))


# --- construction once: runs_enabled ----------------------------------


def _server(**domains: Any) -> Settings:
    return Settings(**server_kwargs(**domains))


RUNTIMES = ("disabled", "unsafe-process", "microvm")


@pytest.mark.parametrize("is_local", [False, True])
@pytest.mark.parametrize("local_backend", [False, True])
@pytest.mark.parametrize("declared", [False, True])
def test_runs_enabled_for_table(
    *, is_local: bool, local_backend: bool, declared: bool
) -> None:
    expected = is_local or local_backend or declared
    assert (
        runs_enabled_for(
            is_local=is_local,
            local_backend_enabled=local_backend,
            backends_declared=declared,
        )
        is expected
    )


BACKENDS_FILES = [
    pytest.param(None, False, id="missing"),
    pytest.param("backends: []\n", False, id="empty-list"),
    pytest.param(ONE_BACKEND, True, id="one-entry"),
    pytest.param("backends: [\n", True, id="broken-yaml"),
    pytest.param("- {name: 2024-13-45}\n", True, id="impossible-date"),
    pytest.param("", True, id="empty-file"),
    pytest.param("- hpc\n", True, id="not-a-mapping"),
    pytest.param("backend: []\n", True, id="no-backends-key"),
    pytest.param("backends:\n", True, id="backends-not-a-list"),
]


@pytest.mark.parametrize("exec_runtime", RUNTIMES)
@pytest.mark.parametrize(("content", "declared"), BACKENDS_FILES)
def test_runs_enabled_follows_the_rule_at_construction(
    tmp_path: Path, exec_runtime: str, content: str | None, *, declared: bool
) -> None:
    if content is not None:
        (tmp_path / "backends.yaml").write_text(content)
    host = EXEC_HOST if exec_runtime != "disabled" else {}
    s = _server(
        app={"data_dir": str(tmp_path)}, runs={"exec_runtime": exec_runtime, **host}
    )
    assert s.runs_enabled is (exec_runtime != "disabled" or declared)


def test_runs_enabled_local_is_true() -> None:
    assert Settings(mode="local").runs_enabled is True


@pytest.mark.parametrize(("content", "declared"), BACKENDS_FILES)
def test_runs_enabled_server_with_local_off_follows_the_backends_file(
    tmp_path: Path, content: str | None, *, declared: bool
) -> None:
    if content is not None:
        (tmp_path / "backends.yaml").write_text(content)
    s = _server(
        app={"data_dir": str(tmp_path)},
        runs={"exec_runtime": "unsafe-process", "local_enabled": False, **EXEC_HOST},
    )
    assert s.runs_enabled is declared


def test_runs_enabled_is_fixed_at_construction(tmp_path: Path) -> None:
    s = _server(app={"data_dir": str(tmp_path)})
    assert s.runs_enabled is False
    (tmp_path / "backends.yaml").write_text(ONE_BACKEND)
    assert s.runs_enabled is False


@pytest.mark.parametrize("local", [True, False], ids=["local", "server"])
def test_capability_properties_follow_mode(*, local: bool) -> None:
    s = Settings(mode="local") if local else _server()
    assert s.redis_enabled is not local
    assert s.backends_editable is local
    assert s.data_dir_confined is not local


def test_worker_settings_are_both_modes() -> None:
    for name in ("worker_kinds", "worker_runs", "worker_tasks", "worker_io"):
        assert f"runs.{name}" not in out_of_scope_fields("local")
    s = Settings(runs={"worker_kinds": "task,io", "worker_runs": 0, "worker_tasks": 3})
    assert s.mode == "local"
    assert s.worker_kind_set == {"task", "io"}
    assert s.worker_caps == {"run": 0, "task": 3, "turn": 4, "io": 8}


def test_local_mode_without_a_bucket_boots() -> None:
    assert Settings(mode="local").store_bucket_enabled is False


def _no_bucket(*keep: str) -> dict[str, Any]:
    kwargs = server_kwargs()
    kwargs["store"] = {
        k: v
        for k, v in kwargs["store"].items()
        if not k.startswith("bucket_") or k in keep
    }
    return kwargs


def test_server_mode_without_a_bucket_raises() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_BUCKET_ENDPOINT"):
        Settings(**_no_bucket())


def test_partial_bucket_settings_name_the_missing_ones() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_BUCKET_NAME") as e:
        Settings(**_no_bucket("bucket_endpoint"))
    assert "PYPSA_APP_STORE_BUCKET_SECRET_ACCESS_KEY" in str(e.value)
    assert "PYPSA_APP_STORE_BUCKET_ENDPOINT" not in str(e.value).split("missing")[-1]


@pytest.mark.parametrize(
    "url",
    [
        "https://hosted.example.org",
        "https://hosted.example.org:8443/x",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://[::1]:8000",
    ],
)
def test_upstream_url_accepts_https_or_loopback_http(url: str) -> None:
    assert Settings(mode="local", app={"upstream_url": url}).app.upstream_url == url


@pytest.mark.parametrize(
    "url",
    [
        "hosted.example",
        "http://hosted.lan:8000",
        "https://",
        "ftp://hosted.example",
        # The plugins speak https to every name but the three loopback ones.
        "http://hosted.localhost:8000",
    ],
)
def test_upstream_url_rejects_a_url_the_plugin_would_misuse(url: str) -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_APP_UPSTREAM_URL"):
        Settings(mode="local", app={"upstream_url": url})


def test_store_bucket_enabled_and_run_tokens_follow_server_mode() -> None:
    off = Settings(mode="local")
    on = Settings(**server_kwargs())
    assert (off.store_bucket_enabled, off.run_tokens_enabled) == (False, False)
    assert (on.store_bucket_enabled, on.run_tokens_enabled) == (True, True)


def test_store_host_per_mode() -> None:
    on = Settings(**server_kwargs(app={"base_url": "https://app.example.org:8443/sub"}))
    assert on.store_host == "app.example.org:8443"
    local = Settings(mode="local", app={"upstream_url": "https://hosted.example.org/x"})
    assert local.store_host == "hosted.example.org"
    assert Settings(mode="local").store_host == ""


def test_a_store_url_sets_the_store_host_apart_from_the_public_base_url() -> None:
    on = Settings(
        **server_kwargs(
            app={"base_url": "https://pypsa.example.com"},
            store={"app_url": "http://localhost:8000"},
        )
    )
    assert on.store_host == "localhost:8000"
    assert on.app_origins == ["https://pypsa.example.com"]


def test_the_store_url_is_server_only_and_https_unless_loopback() -> None:
    with pytest.raises(
        ValueError, match="PYPSA_APP_STORE_APP_URL is a server-mode setting"
    ):
        Settings(mode="local", store={"app_url": "http://localhost:8000"})
    with pytest.raises(
        ValueError, match=r"PYPSA_APP_STORE_APP_URL must be an https://"
    ):
        Settings(**server_kwargs(store={"app_url": "http://api:8000"}))


def test_store_numeric_floors() -> None:
    with pytest.raises(ValueError, match=r"store\.presign_seconds"):
        Settings(**server_kwargs(store={"presign_seconds": 59}))
    with pytest.raises(ValueError, match=r"store\.part_size"):
        Settings(**server_kwargs(store={"part_size": 0}))
    with pytest.raises(ValueError, match=r"store\.max_blob_bytes"):
        Settings(**server_kwargs(store={"max_blob_bytes": 0}))
    with pytest.raises(ValueError, match=r"runs\.token_grace"):
        Settings(**server_kwargs(runs={"token_grace": -1}))


LIMIT_DEFAULTS = {
    "local": {
        "tool_call_budget": 60,
        "exec_timeout": 600,
        "turn_timeout": 1800,
        "exec_output_cap": 262144,
    },
    "server": {
        "tool_call_budget": 25,
        "exec_timeout": 120,
        "turn_timeout": 600,
        "exec_output_cap": 32768,
    },
}


@pytest.mark.parametrize("mode", ["local", "server"])
def test_agent_limit_defaults_follow_the_mode(mode: str) -> None:
    kwargs = server_kwargs() if mode == "server" else {}
    built = Settings(**kwargs)
    for field, value in LIMIT_DEFAULTS[mode].items():
        assert getattr(built.agent, field) == value, field
        assert f"agent.{field}" not in explicit(built)


def test_an_explicit_agent_limit_wins_over_the_local_default() -> None:
    built = Settings(agent={"exec_timeout": 30, "tool_call_budget": 5})
    assert (built.agent.exec_timeout, built.agent.tool_call_budget) == (30, 5)
    assert built.agent.turn_timeout == 1800
    assert {"agent.exec_timeout", "agent.tool_call_budget"} <= set(explicit(built))


def test_an_agent_limit_from_the_environment_wins_over_the_mode_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYPSA_APP_AGENT_TURN_TIMEOUT", "99")
    built = Settings()
    assert built.agent.turn_timeout == 99
    assert built.agent.exec_timeout == 600


def test_local_mode_accepts_the_llm_key_and_base_url() -> None:
    built = Settings(
        agent={"llm_api_key": "sk-local", "llm_base_url": "http://localhost:11434/v1"}
    )
    assert built.agent.llm_api_key == "sk-local"
    assert built.agent.llm_base_url == "http://localhost:11434/v1"


def test_tool_call_budget_has_a_floor() -> None:
    with pytest.raises(ValidationError):
        Settings(agent={"tool_call_budget": 0})


# --- file host ---------------------------------------------------------------

KEYS = [{"kid": "k1", "secret": "s1" * 16}, {"kid": "k2", "secret": "s2" * 16}]


@pytest.mark.parametrize(
    ("domain", "field"),
    [("store", "file_host_url"), ("store", "file_host_keys"), ("app", "base_url")],
)
def test_server_without_a_file_host_requirement_is_refused_naming_the_field(
    domain: str, field: str
) -> None:
    kwargs = _without(server_kwargs(), domain, field)
    env = f"PYPSA_APP_{domain}_{field}".upper()
    with pytest.raises(ValueError, match=env):
        Settings(**kwargs)


@pytest.mark.parametrize(
    ("base_url", "file_host_url"),
    [
        ("https://app.pypsa.org", "https://files.pypsa.org"),
        ("https://app.pypsa.org", "https://app.pypsa.org:8001"),
        ("https://app.pypsa.org", "https://pypsa.org"),
        ("https://app.example.co.uk", "https://files.example.co.uk"),
    ],
    ids=["sibling", "same-host-other-port", "apex", "multi-label-suffix"],
)
def test_file_host_on_the_apps_site_is_refused(
    base_url: str, file_host_url: str
) -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_FILE_HOST_URL"):
        Settings(
            **server_kwargs(
                app={"base_url": base_url}, store={"file_host_url": file_host_url}
            )
        )


@pytest.mark.parametrize(
    ("base_url", "file_host_url"),
    [
        ("https://app.pypsa.org", "https://pypsa-usercontent.org"),
        ("http://localhost:8000", "http://localhost:8001"),
        ("http://localhost:8000", "http://127.0.0.1:8001"),
    ],
    ids=["other-domain", "loopback-pair", "loopback-names"],
)
def test_file_host_on_another_site_passes(base_url: str, file_host_url: str) -> None:
    s = Settings(
        **server_kwargs(
            app={"base_url": base_url}, store={"file_host_url": file_host_url}
        )
    )
    assert s.store.file_host_port == 8001
    assert "store.file_host_port" not in explicit(s)


@pytest.mark.parametrize(
    "file_host_url", ["http://files.example.net", "ftp://files.example.net"]
)
def test_server_file_host_needs_https_unless_loopback(file_host_url: str) -> None:
    with pytest.raises(
        ValueError, match=r"PYPSA_APP_STORE_FILE_HOST_URL must be an https://"
    ):
        Settings(**server_kwargs(store={"file_host_url": file_host_url}))


def test_local_file_host_may_be_plain_http_on_a_lan() -> None:
    s = Settings(
        app={"bind_host": "0.0.0.0"},
        store={"file_host_url": "http://192.168.1.5:8001"},
    )
    assert s.store.file_host_url == "http://192.168.1.5:8001"


def test_local_wildcard_bind_without_a_file_host_url_is_refused() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_FILE_HOST_URL"):
        Settings(app={"bind_host": "0.0.0.0"})


@pytest.mark.parametrize("bind_host", ["127.0.0.1", "::1", "localhost"])
def test_local_loopback_bind_needs_no_file_host_url(bind_host: str) -> None:
    s = Settings(mode="local", app={"bind_host": bind_host})
    assert s.store.file_host_url is None


def test_local_file_host_port_follows_the_app_port() -> None:
    assert Settings(app={"port": 9100}).store.file_host_port == 9101
    s = Settings(app={"port": 9100}, store={"file_host_port": 9500})
    assert s.store.file_host_port == 9500


def test_local_file_host_port_at_the_port_range_bounds() -> None:
    assert Settings(app={"port": 1}).store.file_host_port == 2
    s = Settings(app={"port": 65535}, store={"file_host_port": 65534})
    assert s.store.file_host_port == 65534


def test_server_file_host_port_defaults_to_the_fixed_port() -> None:
    s = Settings(**server_kwargs())
    assert s.store.file_host_port == FILE_HOST_DEFAULT_PORT
    assert "store.file_host_port" not in explicit(s)


@pytest.mark.parametrize(
    ("domain", "field"), [("app", "port"), ("store", "file_host_port")]
)
@pytest.mark.parametrize("value", [-5, 0, 65536, 70000])
def test_out_of_range_port_is_refused(domain: str, field: str, value: int) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(**{domain: {field: value}})
    assert field in str(exc.value)
    assert "65535" in str(exc.value)


def test_local_top_app_port_without_a_file_host_port_is_refused() -> None:
    with pytest.raises(
        ValidationError, match=r"(?s)APP_APP_PORT.*STORE_FILE_HOST_PORT"
    ):
        Settings(app={"port": 65535})


def test_app_origins_server_is_the_base_url_origin() -> None:
    s = Settings(**server_kwargs(app={"base_url": "https://app.pypsa.org/some/path"}))
    assert s.app_origins == ["https://app.pypsa.org"]


def test_app_origins_local_lists_the_loopback_origins() -> None:
    s = Settings(app={"port": 9100, "base_url": "https://me.example.org"})
    assert s.app_origins == [
        "https://me.example.org",
        "http://localhost:9100",
        "http://127.0.0.1:9100",
    ]


def test_keyring_signs_with_the_first_key() -> None:
    s = Settings(**server_kwargs(store={"file_host_keys": KEYS}))
    ring = s.file_host_keyring
    assert [k.kid for k in ring] == ["k1", "k2"]
    assert ring[0].secret.get_secret_value() == "s1" * 16


def test_local_mode_without_keys_gets_one_stable_random_key() -> None:
    first = Settings().file_host_keyring
    assert len(first) == 1
    assert Settings().file_host_keyring[0].secret == first[0].secret


def test_file_host_keys_parse_from_json_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "PYPSA_APP_STORE_FILE_HOST_KEYS",
        '[{"kid": "e1", "secret": "abcdefghij0123456789abcdefghij012"}]',
    )
    assert Settings().file_host_keyring[0].kid == "e1"


@pytest.mark.parametrize(
    "secret",
    [
        "changeme",
        "dev-file-host-secret-not-for-production",
        "short-secret",
        "x" * 31,
    ],
)
def test_server_rejects_placeholder_or_weak_file_host_secrets(secret: str) -> None:
    keys = [{"kid": "k1", "secret": secret}]
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_FILE_HOST_KEYS"):
        Settings(**server_kwargs(store={"file_host_keys": keys}))


def test_server_accepts_a_32_character_file_host_secret() -> None:
    keys = [{"kid": "k1", "secret": "x" * 32}]
    assert Settings(
        **server_kwargs(store={"file_host_keys": keys})
    ).store.file_host_keys


def test_a_bind_localhost_links_cannot_reach_needs_file_host_url() -> None:
    # Links name *.localhost, which browsers resolve to 127.0.0.1/::1, not the bind.
    with pytest.raises(ValidationError, match="PYPSA_APP_STORE_FILE_HOST_URL"):
        Settings(mode="local", app={"bind_host": "127.0.0.2", "port": 8000})


@pytest.mark.parametrize("kid", ["2026.12", "", "a b", "k/1"])
def test_file_host_key_kid_must_be_token_safe(kid: str) -> None:
    with pytest.raises(ValueError, match="kid"):
        Settings(store={"file_host_keys": [{"kid": kid, "secret": "x" * 32}]})


def test_file_host_key_kid_accepts_word_characters() -> None:
    keys = [
        {"kid": "k1", "secret": "x" * 32},
        {"kid": "dev_2026-12", "secret": "y" * 32},
    ]
    assert len(Settings(store={"file_host_keys": keys}).store.file_host_keys) == 2


def test_a_loopback_bind_is_an_allowed_app_origin() -> None:
    s = Settings(
        mode="local",
        app={"bind_host": "127.0.0.2", "port": 8000},
        store={"file_host_url": "http://files.localhost:8001"},
    )
    assert "http://127.0.0.2:8000" in s.app_origins
    assert "http://localhost:8000" in s.app_origins
    v6 = Settings(mode="local", app={"bind_host": "::1", "port": 8000})
    assert "http://[::1]:8000" in v6.app_origins


def test_a_store_url_the_run_launch_refuses_is_refused_at_startup() -> None:
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_APP_URL"):
        Settings(**server_kwargs(store={"app_url": "http://[::1]:8000"}))


def test_a_public_base_url_refuses_a_loopback_file_host() -> None:
    """Compose's localhost fallback must not pass beside a public base URL."""
    with pytest.raises(ValueError, match="PYPSA_APP_STORE_FILE_HOST_URL"):
        Settings(
            **server_kwargs(
                app={"base_url": "https://pypsa.example.com"},
                store={"file_host_url": "http://localhost:8001"},
            )
        )


def test_the_restrictions_are_the_pinned_set() -> None:
    """A bad stored value in one of these must stop the boot, not fall back."""
    assert FIELD_RESTRICTS == {
        "auth.session_ttl",
        "auth.registration_enabled",
        "auth.registration_approval",
        "auth.registration_verify_email",
        "auth.sharing_instance_visible_enabled",
        "infra.ratelimit_enabled",
        "infra.ratelimit_default",
        "infra.ratelimit_login",
        "infra.ratelimit_expensive",
        "infra.ratelimit_feedback",
        "app.cors_origins",
        "store.file_host_code_hosts",
        "store.file_host_data_hosts",
        "store.exclude_patterns",
        "store.file_link_inline_ttl",
        "store.file_link_download_ttl",
        "store.presign_seconds",
        "runs.token_grace",
        "billing.enabled",
        "billing.llm_prices",
        "billing.exec_cpu_hour_rate",
        "billing.backend_core_hour_rates",
    }


@pytest.mark.parametrize(
    "agent",
    [
        {"llm_api_key": "sk-x", "llm_base_url": "https://llm.test/v1"},
        {"llm_api_key": "sk-x", "llm_base_url": "http://localhost:11434/v1"},
        {"llm_api_key": "sk-x", "llm_base_url": "http://127.0.0.1:11434/v1"},
        {"llm_api_key": "sk-x", "llm_base_url": "http://[::1]:11434/v1"},
        {"llm_base_url": "http://ollama.lan:11434/v1"},
        {"llm_api_key": " ", "llm_base_url": "http://ollama.lan:11434/v1"},
        {"llm_base_url": "https://u:hunter2@llm.test/v1"},
    ],
)
def test_llm_url_with_a_credential_accepts_https_or_loopback(
    agent: dict[str, str],
) -> None:
    assert Settings(agent=agent).agent.llm_base_url == agent["llm_base_url"]


@pytest.mark.parametrize(
    "agent",
    [
        {"llm_api_key": "sk-hunter2", "llm_base_url": "http://llm.lan/v1"},
        {"llm_api_key": "sk-hunter2", "llm_base_url": "llm.lan/v1"},
        {"llm_api_key": "sk-hunter2", "llm_base_url": "http://[bad/v1"},
        {"llm_base_url": "http://u:hunter2@llm.lan/v1"},
    ],
)
def test_llm_url_with_a_credential_refuses_plain_http(agent: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(agent=agent)

    message = caught.value.errors()[0]["msg"]
    assert "PYPSA_APP_AGENT_LLM_BASE_URL must be an https:// URL" in message
    assert "hunter2" not in message
    assert "lan" not in message


@pytest.mark.parametrize(
    "url",
    [
        "https://exec.example.com",
        "http://localhost:8000",
        "http://exec-host:8000",
    ],
)
def test_exec_host_url_accepts_https_loopback_or_the_compose_service(url: str) -> None:
    s = _server(runs={**EXEC_HOST, "exec_host_url": url})
    assert s.runs.exec_host_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://exec.example.com:8000",
        "http://exec-host.example.com:8000",
        "ftp://exec-host:8000",
        "http://[bad",
    ],
)
def test_exec_host_url_with_its_secret_refuses_remote_http(url: str) -> None:
    with pytest.raises(ValidationError) as caught:
        _server(runs={"exec_host_url": url, "exec_host_secret": "hunter2" * 3})

    message = caught.value.errors()[0]["msg"]
    assert "PYPSA_APP_RUNS_EXEC_HOST_URL must be an https:// URL" in message
    assert "hunter2" not in message
