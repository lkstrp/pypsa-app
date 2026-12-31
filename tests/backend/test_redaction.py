"""The redaction helpers: URLs and a known key."""

import pytest

from pypsa_app.redaction import mask_key, redact_url


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("postgresql://u:secret@h/db", "postgresql://u:***@h/db"),
        ("redis://:pw@r:6379/0", "redis://:***@r:6379/0"),
        ("postgresql://u@h/db", "postgresql://u@h/db"),
        ("sqlite:////data/pypsa-app.db", "sqlite:////data/pypsa-app.db"),
        ("sqlite:////data/a@b.db", "sqlite:////data/a@b.db"),
        ("(not set)", "(not set)"),
        (
            "postgresql://u:p@ss@Db.Example:5432/x?sslmode=require",
            "postgresql://u:***@Db.Example:5432/x?sslmode=require",
        ),
        ("postgresql://u:a/b?c#d@h:5432/db", "postgresql://u:***@h:5432/db"),
        ("redis://:hunter2@redis:6379/0", "redis://:***@redis:6379/0"),
        ("rediss://user:hunter2@redis:6380/2", "rediss://user:***@redis:6380/2"),
        (
            "redis://redis:6379/0?password=hunter2",
            "redis://redis:6379/0?password=***",
        ),
        ("redis://:hunter2@[::1]:6379/0", "redis://:***@[::1]:6379/0"),
        ("redis://redis:6379/0", "redis://redis:6379/0"),
        (
            "postgresql://u:pw@h/db?password=hunter2&sslmode=require",
            "postgresql://u:***@h/db?password=***&sslmode=require",
        ),
        (
            "postgresql://h/db?Password=a&client_secret=b&token=c&sslkey=d",
            "postgresql://h/db?Password=***&client_secret=***&token=***&sslkey=***",
        ),
    ],
    ids=[
        "user-password",
        "empty-user",
        "no-password",
        "sqlite",
        "sqlite-at",
        "not-set",
        "password-with-at",
        "password-with-delimiters",
        "redis-password",
        "redis-user",
        "query-password",
        "ipv6",
        "plain",
        "query-and-userinfo",
        "secret-query-keys",
    ],
)
def test_redact_url(value: str, expected: str) -> None:
    assert redact_url(value) == expected


@pytest.mark.parametrize(
    ("text", "key", "expected"),
    [
        ("key k-123 refused, k-123", "k-123", "key *** refused, ***"),
        ("nothing to hide", "k-123", "nothing to hide"),
        ("unchanged", "", "unchanged"),
        ("unchanged", None, "unchanged"),
    ],
    ids=["every-occurrence", "absent", "empty", "none"],
)
def test_mask_key(text: str, key: str | None, expected: str) -> None:
    assert mask_key(text, key) == expected
