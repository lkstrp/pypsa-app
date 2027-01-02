"""`record_info`: the headline facts read from a record directory."""

from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pypsa

from pypsa_app.backend.services.networks.info import record_info
from pypsa_app.backend.workdir.record import write_network_record
from tests.support.networks import two_period_network


def test_record_info_counts_the_snapshots_of_every_period(tmp_path: Path) -> None:
    record = tmp_path / "rec"
    write_network_record(two_period_network(), record)

    assert record_info(record)["snapshot_count"] == 4


def test_record_info_counts_components_without_the_type_registries(
    make_record: Callable[[Path], Path], sample_network: pypsa.Network, tmp_path: Path
) -> None:
    sample_network.add("LineType", "own")

    counts = record_info(make_record(tmp_path / "rec"))["components_count"]

    assert counts["Bus"] == 1
    assert counts["Generator"] == 1
    assert counts["Carrier"] == 2
    assert not any(component.endswith("Type") for component in counts)


def test_record_info_holds_the_styles_each_bus_carrier_sets(
    make_record: Callable[[Path], Path], sample_network: pypsa.Network, tmp_path: Path
) -> None:
    n = sample_network
    n.add("Carrier", "heat", color="#aa0000", nice_name="Heat")
    n.add("Carrier", "gas", color="#00aa00")
    n.add("Carrier", "unused", color="#0000aa", nice_name="Unused")
    n.add("Bus", ["b1", "b2"], carrier=["heat", "gas"])

    carriers = record_info(make_record(tmp_path / "rec"))["carriers"]

    assert carriers == {
        "AC": {},
        "gas": {"color": "#00aa00"},
        "heat": {"color": "#aa0000", "nice_name": "Heat"},
    }


def test_record_info_keeps_a_bus_carrier_without_a_row(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b", carrier="AC")
    record = tmp_path / "rec"
    write_network_record(n, record)

    assert record_info(record)["carriers"] == {"AC": {}}


def test_record_info_takes_a_style_that_is_no_text_as_unset(
    make_record: Callable[[Path], Path], tmp_path: Path
) -> None:
    record = make_record(tmp_path / "rec")
    # PyPSA writes text only, so a number comes from another writer.
    rows = record / "dimensions" / "carrier.parquet"
    frame = pd.read_parquet(rows).assign(color=7, nice_name=4.2)
    frame.to_parquet(rows, index=False)

    assert record_info(record)["carriers"] == {"AC": {}}


def test_record_info_reads_one_style_per_carrier_across_scenarios(
    make_record: Callable[[Path], Path], sample_network: pypsa.Network, tmp_path: Path
) -> None:
    sample_network.c.carriers.static["color"] = "#123456"
    sample_network.set_scenarios({"low": 0.5, "high": 0.5})

    info = record_info(make_record(tmp_path / "rec"))

    assert info["carriers"] == {"AC": {"color": "#123456"}}
    assert info["snapshot_count"] == 3
