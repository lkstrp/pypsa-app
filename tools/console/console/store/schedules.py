"""The console's schedules and settings: when a batch runs and with which limits.

Two tables in the console's SQLite file, beside the batch store's. A schedule is
one row; `settings` holds the pass^k `k`, the pass threshold and the price
table as JSON values.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, Field, TypeAdapter, model_validator

if TYPE_CHECKING:
    import builtins
    import sqlite3

    from console.store.db import Database

_SEEDED = "schedules_seeded"


class ModelPrice(BaseModel):
    """EUR per million tokens of each kind."""

    input: float
    output: float
    cache_read: float
    cache_write: float


_PRICES: TypeAdapter[dict[str, ModelPrice | None]] = TypeAdapter(
    dict[str, ModelPrice | None]
)
_FIELDS = [
    "name",
    "schedule",
    "kinds",
    "tier",
    "only_names",
    "trials",
    "until",
    "reuse",
    "aa",
    "token_cap",
    "eur_cap",
    "enabled",
]
_BOOLS = {"reuse", "aa", "enabled"}


class ScheduleIn(BaseModel):
    """The editable fields of a schedule.

    `kinds` and `only_names` are comma-separated. A null `trials` means "k from
    settings when the batch is enqueued, else 1".
    """

    name: str = Field(min_length=1)
    schedule: str
    kinds: str | None = None
    tier: str | None = None
    only_names: str | None = None
    trials: int | None = Field(default=None, ge=1)
    until: Literal["bundle", "results"] = "bundle"
    reuse: bool = True
    aa: bool = False
    token_cap: int | None = Field(default=None, ge=1)
    eur_cap: float | None = Field(default=None, ge=0)
    enabled: bool = False

    @model_validator(mode="after")
    def _needs_a_schedule(self) -> Self:
        if not self.schedule.strip():
            msg = "a schedule needs a cron expression"
            raise ValueError(msg)
        return self


class Schedule(ScheduleIn):
    id: int
    last_batch: str | None = None
    last_state: str | None = None
    created_at: str
    updated_at: str


class Settings(BaseModel):
    k: int | None = Field(default=None, ge=1)
    threshold: float | None = Field(default=None, ge=0, le=1)
    # Days until the sweep deletes, where None is a saved choice to keep everything.
    retention_days: int | None = Field(default=90, ge=1)
    idle_hours: int = Field(default=24, ge=1)
    prices: dict[str, ModelPrice | None] = Field(default_factory=dict)


_SEEDS = (
    ScheduleIn(
        name="regression nightly",
        schedule="0 2 * * *",
        tier="regression",
        trials=None,
    ),
    ScheduleIn(
        name="capability weekly",
        schedule="0 3 * * 0",
        tier="capability",
        trials=1,
    ),
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _to_schedule(raw: sqlite3.Row) -> Schedule:
    data = dict(raw)
    for name in _BOOLS:
        data[name] = bool(data[name])
    return Schedule.model_validate(data)


class ScheduleStore:
    """Schedules and settings in the shared database."""

    def __init__(self, db: Database) -> None:
        self._lock = db.lock
        self._conn = db.conn

    def _values(self, data: ScheduleIn) -> builtins.list[object]:
        dumped = data.model_dump()
        return [int(dumped[f]) if f in _BOOLS else dumped[f] for f in _FIELDS]

    def list(self) -> builtins.list[Schedule]:
        with self._lock:
            raws = self._conn.execute("SELECT * FROM schedules ORDER BY id").fetchall()
        return [_to_schedule(raw) for raw in raws]

    def get(self, schedule_id: int) -> Schedule | None:
        with self._lock:
            raw = self._conn.execute(
                "SELECT * FROM schedules WHERE id = ?", (schedule_id,)
            ).fetchone()
        return None if raw is None else _to_schedule(raw)

    def _insert(self, data: ScheduleIn) -> int:
        now = _now()
        marks = ", ".join("?" * (len(_FIELDS) + 2))
        cur = self._conn.execute(
            f"INSERT INTO schedules ({', '.join(_FIELDS)}, created_at, updated_at) "  # noqa: S608
            f"VALUES ({marks})",
            [*self._values(data), now, now],
        )
        if cur.lastrowid is None:
            msg = "insert returned no row id"
            raise RuntimeError(msg)
        return cur.lastrowid

    def create(self, data: ScheduleIn) -> Schedule:
        with self._lock, self._conn:
            schedule_id = self._insert(data)
        created = self.get(schedule_id)
        if created is None:
            msg = "created schedule vanished"
            raise RuntimeError(msg)
        return created

    def update(self, schedule_id: int, data: ScheduleIn) -> Schedule | None:
        sets = ", ".join(f"{f} = ?" for f in _FIELDS)
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"UPDATE schedules SET {sets}, updated_at = ? WHERE id = ?",  # noqa: S608
                [*self._values(data), _now(), schedule_id],
            )
        return self.get(schedule_id) if cur.rowcount else None

    def delete(self, schedule_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM schedules WHERE id = ?", (schedule_id,)
            )
        return cur.rowcount > 0

    def set_last(self, schedule_id: int, batch: str, state: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE schedules SET last_batch = ?, last_state = ? WHERE id = ?",
                (batch, state, schedule_id),
            )

    def seed_defaults(self) -> bool:
        """Insert the two disabled seeds once: an empty table, never seeded."""
        with self._lock, self._conn:
            empty = self._conn.execute("SELECT 1 FROM schedules LIMIT 1").fetchone()
            seeded = self._conn.execute(
                "SELECT 1 FROM settings WHERE key = ?", (_SEEDED,)
            ).fetchone()
            if empty is not None or seeded is not None:
                return False
            for seed in _SEEDS:
                self._insert(seed)
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, 'true')", (_SEEDED,)
            )
        return True

    def settings(self, models: tuple[str, ...]) -> Settings:
        """Return the settings with `prices` holding exactly `models`.

        A model without a stored price maps to None.
        """
        with self._lock:
            raws = self._conn.execute("SELECT key, value FROM settings").fetchall()
        stored = {raw["key"]: raw["value"] for raw in raws}
        values = {
            key: json.loads(stored[key])
            for key in Settings.model_fields
            if key in stored and key != "prices"
        }
        held = _PRICES.validate_json(stored.get("prices", "{}"))
        values["prices"] = {model: held.get(model) for model in models}
        return Settings.model_validate(values)

    def put_settings(self, value: Settings, models: tuple[str, ...]) -> None:
        """Write `value`, keeping only the prices of `models`."""
        prices = {model: value.prices.get(model) for model in models}
        pairs = {
            "k": json.dumps(value.k),
            "threshold": json.dumps(value.threshold),
            "idle_hours": json.dumps(value.idle_hours),
            "prices": _PRICES.dump_json(prices).decode(),
        }
        # The default must not replace a saved None, or the sweep deletes for good.
        if "retention_days" in value.model_fields_set:
            pairs["retention_days"] = json.dumps(value.retention_days)
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(pairs.items()),
            )
