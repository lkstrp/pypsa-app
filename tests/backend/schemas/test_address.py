"""The document form of the address: `<kind>:<id>[@<version>]`."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.address import Address


@pytest.mark.parametrize(
    ("text", "surface", "version"),
    [
        ("chart:abc", "chart:abc", None),
        ("chart:abc@3", "chart:abc", 3),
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
