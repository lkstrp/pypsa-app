"""Lettering `currency` in a chart's unit from the records' stamps."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.charts import ChartPayload
from pypsa_app.backend.services.charts.currency import letter_currency, letter_notes
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.workdir.conversion import convert_to_record
from pypsa_app.backend.workdir.manifest import (
    RECORD_FORMAT,
    ConversionStamp,
)
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("comparison")


def _manifest(root: Path, name: str, currency: str | None) -> Path:
    """A record directory of nothing but the manifest `read_stamp` reads."""
    stamp = ConversionStamp(
        format=RECORD_FORMAT, name=name, origin="converted", currency=currency
    )
    record = root / name
    record.mkdir()
    meta = {"pypsa_app": stamp.model_dump()}
    (record / "manifest.json").write_text(json.dumps({"meta": meta}))
    return record


@pytest.mark.parametrize(
    ("codes", "unit"),
    [
        (["EUR"], "EUR / MWh"),
        (["EUR", "EUR"], "EUR / MWh"),
        (["EUR", "USD"], "currency / MWh"),
        (["EUR", None], "currency / MWh"),
        ([None, None], "currency / MWh"),
    ],
)
def test_a_unit_is_lettered_when_every_stamp_names_one_code(
    tmp_path: Path, codes: list[str | None], unit: str
) -> None:
    records = [_manifest(tmp_path, f"r{i}", code) for i, code in enumerate(codes)]

    assert letter_currency("currency / MWh", records) == unit
    assert letter_notes(["1 bn currency", "currency_x stays"], records) == [
        f"1 bn {unit.split()[0]}",
        "currency_x stays",
    ]
    assert letter_currency("MWh", records) == "MWh"
    assert letter_currency(None, records) is None


def test_a_record_without_a_stamp_letters_nothing(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text("{}")

    assert letter_currency("currency", [tmp_path]) == "currency"
    assert letter_notes(["1 bn currency"], [tmp_path]) == ["1 bn currency"]


def test_a_rendered_payload_is_lettered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = ChartPayload.model_construct(
        data=None,
        unit="currency",
        notes=["net system cost -1 bn currency"],
        carriers={},
    )
    monkeypatch.setattr(SOURCES["cost_treemap"], "render", lambda *_a, **_k: payload)

    out = render_payload("cost_treemap", {}, [_manifest(tmp_path, "r", "EUR")], ["n"])

    assert out.unit == "EUR"
    assert out.notes == ["net system cost -1 bn EUR"]


def _stamped(
    store: FixtureStore, tmp_path: Path, codes: list[str | None]
) -> list[Path]:
    """Records of the comparison fixture's networks, stamped with `codes`."""
    members = store.get("comparison").members[: len(codes)]
    records: list[Path] = []
    for i, (member, code) in enumerate(zip(members, codes, strict=True)):
        source = tmp_path / f"{i}.nc"
        member.network.export_to_netcdf(source)
        dest = tmp_path / f"{i}.record"
        convert_to_record(
            source,
            dest,
            staging_root=tmp_path / "staging",
            origin="converted",
            source_path=None,
            run_id=None,
            display_name=source.name,
            replace=True,
            currency=code,
        )
        records.append(dest)
    return records


def _unit(store: FixtureStore, tmp_path: Path, codes: list[str | None]) -> str | None:
    records = _stamped(store, tmp_path, codes)
    networks = store.get("comparison").networks
    query = {"metric": "capex", "groupby": ["carrier"]}
    return render_payload("statistics", query, records, networks[: len(records)]).unit
