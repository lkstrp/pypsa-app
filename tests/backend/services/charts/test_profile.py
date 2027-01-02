"""The record profile over the fixture store, and its per-version cache."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.profile import (
    network_catalogue,
    record_profile,
)
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import engine
from tests.backend.services.charts.helpers import bound_over
from tests.recordstats.fixtures import group_of
from tests.support.catalogue import catalogue
from tests.support.networks import add_example_project
from tests.support.users import admin_user

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import FrameType

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload
    from tests.recordstats.fixtures import FixtureStore

_MANIFEST = "manifest.json"


@group_of("carbon_management")
def test_co2_store_is_not_storage(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    profile = record_profile(member.record)
    assert profile.atmosphere is not None
    assert profile.solved
    mass = [b for b in profile.bus_carriers if b.mass]
    assert mass
    stores = set(stats_fixtures.reader(member).static("Store", ["carrier"])["carrier"])
    co2_only = {c for c in stores if c not in profile.storage_carriers}
    assert co2_only


def test_only_a_co2_store_skips_storage_dispatch(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "co2"], unit=["MW", "t_co2"])
    n.add("Bus", "b", carrier="AC")
    n.add("Bus", "atmosphere", carrier="co2", unit="t_co2")
    n.add("Store", "sink", bus="atmosphere", carrier="co2", e_nom=10)
    record = tmp_path / "n.record"
    write_network_record(n, record)
    profile = record_profile(record).model_copy(update={"solved": True})
    assert profile.storage_carriers == []
    skipped = {e.slug: e.skipped for e in catalogue(profile, "n")}
    assert skipped["storage-dispatch"] == "NO_STORAGE"


@group_of("carbon_management")
def test_profile_facts(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    profile = record_profile(member.record)
    assert profile.bus_count == profile.components["Bus"]
    assert profile.stochastic is False
    assert profile.horizon is not None
    assert profile.electricity is not None
    catalogue = network_catalogue(member.record, member.id)
    assert catalogue.profile == profile
    assert len(catalogue.entries) == 10


@group_of("carbon_management")
def test_cache_follows_the_record_version(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    first = record_profile(member.record)
    assert record_profile(member.record) is first
    manifest = member.record / _MANIFEST
    stamp = manifest.stat().st_mtime_ns + 1_000_000_000
    os.utime(manifest, ns=(stamp, stamp))
    rebuilt = record_profile(member.record)
    assert rebuilt is not first
    assert rebuilt == first


@group_of("stochastic_nominal")
def test_stochastic_flag(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("stochastic_nominal").members[0]
    assert record_profile(member.record).stochastic is True


def _solved_record(path: Path, *, sector_load: bool) -> Path:
    """Write a solved network with one generator on an AC bus.

    `sector_load` adds a demand behind a distribution grid.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "grid", carrier="AC")
    n.add("Generator", "supply", bus="grid", p_nom=10, marginal_cost=[0.0, 20.0])
    if sector_load:
        n.add("Bus", "local", carrier="low voltage")
        n.add("Link", "distribution", bus0="grid", bus1="local", p_nom=10)
        n.add("Load", "demand", bus="local", p_set=1)
    assert n.optimize(solver_name="highs", log_to_console=False) == ("ok", "optimal")
    write_network_record(n, path)
    return path


def _price_duration(record: Path) -> ChartDefinition:
    entries = network_catalogue(record, "n").entries
    entry = next(e for e in entries if e.slug == "price-duration")
    assert entry.skipped is None
    assert entry.definition is not None
    return entry.definition


def _draw(definition: ChartDefinition, record: Path) -> ChartPayload:
    return render_definition(definition, bound_over("records", {"n": record}))


def test_every_offered_definition_draws(db: Session) -> None:
    record = add_example_project(db, admin_user(db)).record_dir

    listed = network_catalogue(record, "n")

    assert listed.profile.electricity == "AC"
    definitions = [e.definition for e in listed.entries if e.definition is not None]
    assert definitions
    for definition in definitions:
        _draw(definition, record)


def _engine_calls(fn: Callable[[], object]) -> int:
    """Count the statistics the engine computes while `fn` runs."""
    calls = 0

    def profiler(frame: FrameType, event: str, _arg: object) -> None:
        nonlocal calls
        code = frame.f_code
        if (
            event == "call"
            and code.co_filename == engine.__file__
            and code.co_name in {"compute_on_reader", "compute_statistics"}
        ):
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        fn()
    finally:
        sys.setprofile(previous)
    return calls


def test_price_duration_draws_demand_behind_a_distribution_grid(
    tmp_path: Path,
) -> None:
    record = _solved_record(tmp_path / "n.record", sector_load=True)
    data = _draw(_price_duration(record), record).model_dump()["data"]
    value = data["columns"].index("value")
    assert sorted(row[value] for row in data["rows"]) == [0.0, 20.0]


def test_price_duration_without_withdrawals_is_offered_and_refused_on_draw(
    tmp_path: Path,
) -> None:
    record = _solved_record(tmp_path / "n.record", sector_load=False)
    definition = _price_duration(record)
    with pytest.raises(UnprocessableError) as raised:
        _draw(definition, record)
    assert "has no values" in raised.value.detail


def test_listing_the_figures_runs_no_statistic(tmp_path: Path) -> None:
    # A fresh path, so the profile cache is cold.
    record = _solved_record(tmp_path / "n.record", sector_load=True)
    assert _engine_calls(lambda: network_catalogue(record, "n")) == 0
    definition = _price_duration(record)
    # The counter sees the engine when a figure is drawn.
    assert _engine_calls(lambda: _draw(definition, record)) >= 1
