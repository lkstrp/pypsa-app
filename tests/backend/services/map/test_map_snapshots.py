"""The map snapshots endpoint, the raw axis plus its timestamp flag.

Asserted through HTTP, on the `write_record_network` and `dispatch_network` helpers
of `tests/support/networks.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.services.map.snapshots import network_map_snapshots
from pypsa_app.backend.services.map.values import network_source_values
from recordstats import open_record
from tests.support.networks import (
    RecordedNetwork,
    dispatch_network,
)
from tests.support.record_copies import (
    recorded_copy,
    solved_dispatch_network,
    template,
)

if TYPE_CHECKING:
    import httpx
    import pypsa
    from fastapi import APIRouter, FastAPI


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("map_records")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


@dataclass(frozen=True)
class SnapshotsClient:
    client: TestClient
    record: RecordedNetwork

    def get(self) -> httpx.Response:
        return self.record.get(self.client, "map/snapshots")

    def fetch(self) -> dict[str, Any]:
        res = self.get()
        assert res.status_code == 200, res.text
        return res.json()


@dataclass(frozen=True)
class Dispatched:
    solved: SnapshotsClient
    network: pypsa.Network


@pytest.fixture
def dispatched(app: FastAPI) -> Dispatched:
    client = SnapshotsClient(TestClient(app), recorded_copy(solved_dispatch_network))
    return Dispatched(solved=client, network=template(solved_dispatch_network)[0])


def test_the_snapshot_body_is_the_services_axis_horizon_and_offered_steps(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch()
    path = dispatched.solved.record.record_dir
    with open_record(path) as reader:
        horizon = reader.horizon()

    assert body == network_map_snapshots(path).model_dump(mode="json")
    assert body["datetime"] is True
    assert body["snapshots"] == [ts.isoformat() for ts in dispatched.network.snapshots]
    assert body["horizon"] == horizon
    assert body["offered"] == ["all", "M", "W", "D", "snapshot"]


@pytest.mark.parametrize("step", ["M", "W", "D"])
def test_the_bucket_starts_match_the_values_read(step: str) -> None:
    path = template(solved_dispatch_network)[1]
    snapshots = network_map_snapshots(path)
    values = network_source_values(
        path, None, "bus", "s:energy_balance", step=step, start=None, end=None
    )

    assert values.steps is not None
    assert snapshots.steps[step] == values.steps.start


def test_a_daily_axis_drops_the_day_step() -> None:
    def daily() -> pypsa.Network:
        days = pd.date_range("2024-01-01", periods=6, freq="D")
        return dispatch_network(snapshots=days)

    offered = network_map_snapshots(template(daily)[1]).offered

    assert offered == ["all", "M", "W", "snapshot"]
