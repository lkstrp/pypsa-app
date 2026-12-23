"""The batch worker: runs one batch from its row in the console store.

`python -m console.evals.worker <batch>` is what the console's runner starts. The
row holds the request frozen at enqueue time; everything else a batch needs is a
constant here or a setting.
"""

from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING

from pydantic import ValidationError
from pydantic_settings import SettingsError

from console.config import ConsoleConfig
from console.evals.capability import tile_seeds
from console.evals.caps import BatchCaps
from console.evals.driver import (
    ForeignCurrencyError,
    Plan,
    draw_variants,
    drive,
)
from console.evals.gate import regression_gate
from console.evals.personas import load_personas, pick, seed_opener
from console.evals.records import trial_rows
from console.evals.report import BatchManifest, now
from console.store.batches import BatchRecord, BatchStore
from console.store.db import StoreError, open_db

if TYPE_CHECKING:
    from console.client import AppClient
    from console.evals.personas import Persona
    from console.evals.sim import SimUser

_CONFIG_ERROR = 2
_WORKERS = 4
_STUDY_WORKERS = 1
_VARIANTS = 1


def _error(msg: str) -> int:
    print(f"config error: {msg}", file=sys.stderr)  # noqa: T201, reported to the runner's tail
    return _CONFIG_ERROR


def _split(text: str | None) -> list[str] | None:
    return text.split(",") if text else None


def _pick(row: BatchRecord) -> list[Persona]:
    return pick(
        load_personas(),
        only=_split(row.only_names),
        kinds=_split(row.kinds),
        tiers=_split(row.tier),
    )


def _manifest(
    row: BatchRecord, chosen: list[Persona], config: ConsoleConfig
) -> BatchManifest:
    request = {
        "kinds": row.kinds,
        "tier": row.tier,
        "only": row.only_names,
        "trials": row.trials,
        "until": row.until,
        "reuse": row.reuse,
        "aa": row.aa,
        "token_cap": row.token_cap,
        "eur_cap": row.eur_cap,
    }
    return BatchManifest(
        batch=row.batch,
        started_at=now(),
        args={k: str(v) for k, v in request.items() if v is not None},
        kinds=sorted({cand.kind for cand in chosen}),
        workers=_WORKERS,
        study_workers=_STUDY_WORKERS,
        until=row.until,
        token_cap=row.token_cap,
        eur_cap=row.eur_cap,
        aa=row.aa,
        sim_model=config.sim_model,
        planned_trials=len(chosen) * row.trials * (2 if row.aa else 1),
    )


def _claim(config: ConsoleConfig, batch: str) -> BatchRecord | str:
    """Return the batch's row, or why it cannot run."""
    db = open_db(config.db_path)
    try:
        row = BatchStore(db).batch_row(batch)
    finally:
        db.close()
    if row is None:
        return f"no batch {batch!r}"
    if row.state != "running":
        return f"batch {batch!r} is {row.state}, not running"
    return row


def run_batch(
    batch: str,
    config: ConsoleConfig,
    *,
    client: AppClient | None = None,
    sim: SimUser | None = None,
) -> int:
    """Run `batch`, write its pins, outcomes and finish onto the store.

    Returns 1 when the regression gate fails, else 0 (2 when it cannot run).
    """
    try:
        claimed = _claim(config, batch)
    except StoreError as exc:
        return _error(str(exc))
    if isinstance(claimed, str):
        return _error(claimed)
    row = claimed
    try:
        chosen = _pick(row)
    except ValueError as exc:
        return _error(str(exc))
    if not chosen:
        return _error("no persona selected")
    seeds = tile_seeds(config.app_repo_path)
    chosen = [
        seed_opener(cand, seeds) for cand in draw_variants(chosen, batch, _VARIANTS)
    ]
    plan = Plan(
        batch=batch,
        until=row.until,
        workers=_WORKERS,
        study_workers=_STUDY_WORKERS,
        variants=_VARIANTS,
        cap_eur=config.budget_eur,
        caps=BatchCaps(row.token_cap, row.eur_cap),
    )
    manifest = _manifest(row, chosen, config)
    try:
        asyncio.run(
            drive(
                chosen,
                config,
                plan,
                client,
                sim,
                manifest,
                trials=row.trials * (2 if row.aa else 1),
                reuse_days=config.reuse_window_days if row.reuse else None,
            )
        )
    except ForeignCurrencyError as exc:
        return _error(str(exc))
    db = open_db(config.db_path)
    try:
        rows = trial_rows(BatchStore(db), batch)
    finally:
        db.close()
    gate = regression_gate(rows, manifest.gate_k, manifest.gate_threshold)
    return int(gate.failed)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m console.evals.worker <batch>", file=sys.stderr)  # noqa: T201, the internal entry point's usage
        return _CONFIG_ERROR
    try:
        config = ConsoleConfig()
    except (SettingsError, ValidationError) as exc:
        return _error(str(exc))
    return run_batch(args[0], config)


if __name__ == "__main__":
    sys.exit(main())
