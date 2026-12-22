"""Tests for argon2id password hashing."""

import pytest

from pypsa_app.backend.auth.password import (
    hash_password,
    verify_password,
)
from pypsa_app.backend.schemas.auth import MIN_PASSWORD_LENGTH


def test_min_password_length_is_eight() -> None:
    assert MIN_PASSWORD_LENGTH == 8


def test_hash_is_argon2id_and_not_the_plaintext() -> None:
    digest = hash_password("correct horse battery")
    assert digest != "correct horse battery"
    assert digest.startswith("$argon2id$")


def test_hash_is_salted_so_two_hashes_of_one_password_differ() -> None:
    assert hash_password("same-password") != hash_password("same-password")


@pytest.mark.parametrize(
    ("attempt", "accepted"),
    [("s3cret-password", True), ("wrong-password", False)],
    ids=["right", "wrong"],
)
def test_verify_accepts_only_the_right_password(
    *, attempt: str, accepted: bool
) -> None:
    digest = hash_password("s3cret-password")
    assert verify_password(attempt, digest) is accepted


def test_verify_returns_false_on_a_malformed_hash_and_never_raises() -> None:
    assert verify_password("anything", "not-a-real-hash") is False
    assert verify_password("anything", "") is False
