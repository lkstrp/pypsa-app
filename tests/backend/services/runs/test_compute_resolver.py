"""`resolve.resolver` is the one place a backend row becomes a `ComputeBackend`."""

from __future__ import annotations

import uuid

import pytest

from pypsa_app.backend import process_state
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.services.runs.compute import resolve
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend


def _row() -> ComputeBackendRow:
    return ComputeBackendRow(name="x", type="local", is_active=True)


def test_resolve_backend_returns_the_installed_fake_for_any_row() -> None:
    fake = install_fake_backend(FakeComputeBackend())

    project_id = uuid.uuid4()

    assert resolve.resolve_backend(_row(), project_id) is fake
    assert fake.resolved_for == [project_id]


def test_reset_restores_compute_backend_for() -> None:
    install_fake_backend(FakeComputeBackend())

    process_state.reset()

    assert resolve.resolver.current() is resolve.compute_backend_for


def test_resolve_backend_refuses_an_inactive_row_unless_asked() -> None:
    fake = install_fake_backend(FakeComputeBackend())
    row = ComputeBackendRow(name="x", type="local", is_active=False)

    with pytest.raises(UnavailableError, match="inactive"):
        resolve.resolve_backend(row, uuid.uuid4())
    assert resolve.resolve_backend(row, uuid.uuid4(), include_inactive=True) is fake
