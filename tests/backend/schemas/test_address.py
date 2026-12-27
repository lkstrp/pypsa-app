"""The document form of the address: `<kind>:<id>[@<version>]`."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.address import Address


@pytest.mark.parametrize(
    ("text", "surface", "version"),
    [
        ("chart:abc", "chart:abc", None),
        ("chart:abc@3", "chart:abc", 3),
        ("table:abc", "table:abc", None),
        ("table:abc@3", "table:abc", 3),
        ("report:q3-results@12", "report:q3-results", 12),
        ("map:abc@1", "map:abc", 1),
    ],
)
def test_a_document_address_parses_and_prints(
    text: str, surface: str, version: int | None
) -> None:
    address = Address.parse(text)

    assert (address.surface, address.version) == (surface, version)
    assert (address.section, address.item) == (None, None)
    assert str(address) == text


@pytest.mark.parametrize(
    "text",
    [
        "chart:abc@0",
        "chart:abc@x",
        "chart:abc@",
        "chart:abc@-1",
        "chart:abc@1.5",
        "chart:abc#results",
        "chart:abc#results/x",
        "table:abc#results",
        "chart:",
        "chart:@3",
    ],
)
def test_a_bad_document_address_is_refused(text: str) -> None:
    with pytest.raises(UnprocessableError):
        Address.parse(text)


def test_at_is_part_of_the_path_for_other_kinds() -> None:
    address = Address.parse("network:runs/a@2/n.nc#results/energy")

    assert address.surface == "network:runs/a@2/n.nc"
    assert (address.section, address.item, address.version) == (
        "results",
        "energy",
        None,
    )
    assert str(address) == "network:runs/a@2/n.nc#results/energy"


def test_a_report_names_one_of_its_charts() -> None:
    address = Address.parse("report:q3-results#charts/1a2b3c4d")

    assert address == Address(
        surface="report:q3-results", section="charts", item="1a2b3c4d"
    )
    assert str(address) == "report:q3-results#charts/1a2b3c4d"


@pytest.mark.parametrize(
    "text",
    [
        "report:abc#results/x",
        "report:abc#charts",
        "report:abc#charts/",
        "report:abc#charts/a/b",
        "report:abc#charts/a@2",
        "report:abc@2#charts/a",
        "report:#charts/a",
        "map:abc#charts/a",
        "chart:abc#charts/a",
    ],
)
def test_only_a_report_chart_takes_a_section(text: str) -> None:
    with pytest.raises(UnprocessableError):
        Address.parse(text)
