"""Exporting a network record back to netCDF, on demand.

The only way netcdf leaves the app: nothing is cached or stored, a temp file
is built per request and unlinked once the response has streamed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router
from pypsa_app.backend.settings import settings
from tests.support.networks import dispatch_network, solved
from tests.support.record_copies import recorded_copy, template

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("network_export")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((router, "/projects"),)


def test_export_round_trips_the_uploaded_fixture_and_names_the_download(
    app: FastAPI, tmp_path: Path
) -> None:
    network = template(dispatch_network)[0]
    record = recorded_copy(dispatch_network, "networks/grid.record")

    res = record.get(TestClient(app), "export")

    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/x-netcdf"
    assert res.headers["content-disposition"] == 'attachment; filename="grid.nc"'
    assert res.headers["x-content-type-options"] == "nosniff"
    # TestClient runs the response's background tasks synchronously, so the
    # temp file the export streamed from is already unlinked.
    assert settings.scratch_path.is_dir()
    assert list(settings.scratch_path.glob("*.nc")) == []

    out = tmp_path / "exported.nc"
    out.write_bytes(res.content)
    exported = pypsa.Network(str(out))

    assert list(exported.c.buses.static.index) == list(network.c.buses.static.index)
    assert list(exported.c.generators.static.index) == list(
        network.c.generators.static.index
    )
    assert pd.DatetimeIndex(exported.snapshots).equals(
        pd.DatetimeIndex(network.snapshots)
    )


def _solved_with_meta() -> pypsa.Network:
    network = dispatch_network()
    network.meta = {"study": "round trip", "revision": 3}
    return solved(network)


def test_export_round_trips_meta_and_the_objective(
    app: FastAPI, tmp_path: Path
) -> None:
    """The record carries the network's `meta` and its solved objective, so
    the exported file reads back with both."""
    network = template(_solved_with_meta)[0]
    record = recorded_copy(_solved_with_meta)

    res = record.get(TestClient(app), "export")

    assert res.status_code == 200, res.text
    out = tmp_path / "exported.nc"
    out.write_bytes(res.content)
    exported = pypsa.Network(str(out))

    assert exported.meta == network.meta
    assert exported.objective == pytest.approx(network.objective)
    assert exported.objective_constant == pytest.approx(network.objective_constant)


@pytest.mark.parametrize(
    ("stem", "expected_filename"),
    [
        # Some ASCII survives the strip.
        ("网格 café ⚡", "caf.nc"),  # codespell:ignore caf
        # Nothing does: the "network" fallback kicks in.
        ("网格电网", "network.nc"),
    ],
)
def test_export_of_a_non_ascii_named_record_uses_an_ascii_filename(
    app: FastAPI, stem: str, expected_filename: str
) -> None:
    """A non-ASCII name must not reach the header verbatim.

    starlette encodes response headers as latin-1, so an un-stripped CJK
    character or emoji would raise UnicodeEncodeError while building the
    response and surface as a generic 500 instead of a download.
    """
    record = recorded_copy(dispatch_network, f"networks/{stem}.record")

    res = record.get(TestClient(app), "export")

    assert res.status_code == 200, res.text
    disposition = res.headers["content-disposition"]
    disposition.encode("ascii")  # raises if any non-ASCII slipped through
    assert disposition == f'attachment; filename="{expected_filename}"'
