"""A network record's headline facts: snapshots, component counts, carrier styles."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypedDict

from recordstats import open_record

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.schemas.network import NetworkCarrier
    from recordstats import RecordReader

_STYLE_COLUMNS: tuple[Literal["color", "nice_name"], ...] = ("color", "nice_name")


class RecordInfo(TypedDict):
    """The facts `NetworkDetail` adds to a network's listing entry."""

    snapshot_count: int
    components_count: dict[str, int]
    carriers: dict[str, NetworkCarrier]


def _carrier_styles(reader: RecordReader) -> dict[str, NetworkCarrier]:
    """Each carrier a bus uses, with the colour and name its Carrier row sets.

    PyPSA stores an unset one as an empty string.
    """
    used = reader.carriers()
    styles: dict[str, NetworkCarrier] = {}
    if used and "Carrier" in reader.components:
        held = reader.static_columns("Carrier")
        columns = [c for c in _STYLE_COLUMNS if c in held]
        # A network with scenarios holds one row per scenario.
        frame = reader.static("Carrier", columns).drop_duplicates("name")
        for row in frame.to_dict("records"):
            style: NetworkCarrier = {}
            for column in columns:
                if isinstance(row[column], str) and row[column]:
                    style[column] = row[column]
            styles[row["name"]] = style
    return {carrier: styles.get(carrier, {}) for carrier in used}


def record_info(record_dir: Path) -> RecordInfo:
    """Return the headline facts of the record at `record_dir`, read lazily from it.

    The snapshot count spans every investment period. Component counts skip the
    `*Type` registries.
    """
    with open_record(record_dir) as reader:
        return {
            "snapshot_count": reader.snapshot_count,
            "components_count": {
                component: count
                for component, count in reader.component_counts().items()
                if not component.endswith("Type")
            },
            "carriers": _carrier_styles(reader),
        }
