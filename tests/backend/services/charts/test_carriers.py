"""`carrier_styles`: carrier colours and nice names read from records."""

from pathlib import Path

from pypsa_app.backend.schemas.charts import CarrierStyle
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.workdir.record import write_network_record
from tests.recordstats.networks import timed_network


def _record(path: Path, carriers: dict[str, tuple[str, str]]) -> Path:
    n = timed_network()
    n.add("Bus", "b0")
    for name, (color, nice_name) in carriers.items():
        n.add("Carrier", name, color=color, nice_name=nice_name)
    write_network_record(n, path)
    return path


def test_the_first_record_that_names_a_carrier_styles_it(tmp_path: Path) -> None:
    n = timed_network()
    n.add("Bus", "b0")
    bare = tmp_path / "bare"
    write_network_record(n, bare)
    first = _record(tmp_path / "a", {"wind": ("#111111", "First"), "gas": ("", "Gas")})
    second = _record(
        tmp_path / "b", {"wind": ("#222222", "Second"), "solar": ("#333333", "Solar")}
    )

    styles = carrier_styles([bare, first, second], ["wind", "gas", "solar", "absent"])

    assert styles == {
        "wind": CarrierStyle(color="#111111", nice_name="First"),
        "gas": CarrierStyle(color=None, nice_name="Gas"),
        "solar": CarrierStyle(color="#333333", nice_name="Solar"),
    }
    assert set(carrier_styles([first, second], ["solar"])) == {"solar"}
    assert carrier_styles([first], []) == {}
