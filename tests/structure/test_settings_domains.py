"""The settings model is `mode` plus one-word domains, so env parsing is unambiguous."""

import re

from pypsa_app.backend.settings import CATEGORY_ORDER, DOMAINS, FIELDS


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
        "katalog",
        "runs",
        "agent",
        "billing",
    ]


def test_every_field_category_is_declared_and_used() -> None:
    used = {spec.category for spec in FIELDS.values()}
    assert used <= set(CATEGORY_ORDER)
    assert set(CATEGORY_ORDER) <= used
