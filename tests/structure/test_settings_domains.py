"""The settings model is `mode` plus one-word domains, so env parsing is unambiguous."""

import re

from pydantic import BaseModel

from pypsa_app.backend.settings import CATEGORY_ORDER, DOMAINS, FIELDS, Settings


def test_every_root_field_but_mode_is_a_domain() -> None:
    outside = [
        name
        for name, info in Settings.model_fields.items()
        if name != "mode"
        and not (
            isinstance(info.annotation, type) and issubclass(info.annotation, BaseModel)
        )
    ]
    assert outside == []


def test_root_fields_are_exactly_mode_and_the_domains() -> None:
    assert set(Settings.model_fields) == {"mode", *DOMAINS}


def test_no_flat_alias_remains_on_settings() -> None:
    retired = [
        "upstream_url",
        "app_port",
        "data_dir",
        "store_url",
        "store_dir",
        "file_host_url",
        "store_bucket_name",
        "database_url",
        "redis_url",
        "session_ttl",
        "auth_registration_enabled",
        "smtp_host",
        "oidc_only",
        "max_upload_size_mb",
        "run_max_duration",
        "exec_runtime",
        "worker_kinds",
        "agent_llm_api_key",
        "billing_enabled",
    ]
    assert [name for name in retired if hasattr(Settings, name)] == []


def test_domain_names_are_one_lowercase_word() -> None:
    assert DOMAINS
    for domain in DOMAINS:
        assert re.fullmatch(r"[a-z]+", domain), domain


def test_domain_declaration_order() -> None:
    assert list(DOMAINS) == [
        "app",
        "store",
        "infra",
        "auth",
        "networks",
        "runs",
        "agent",
        "billing",
    ]


def test_every_field_category_is_declared_and_used() -> None:
    used = {spec.category for spec in FIELDS.values()}
    assert used <= set(CATEGORY_ORDER)
    assert set(CATEGORY_ORDER) <= used


def test_field_names_are_dotted_by_domain_except_mode() -> None:
    assert FIELDS["mode"].domain is None
    for name, spec in FIELDS.items():
        if name != "mode":
            assert name == f"{spec.domain}.{spec.field}"
