"""Batch store: which batch, trial and interview owns a session, and how it went.

Tables of the console's SQLite file, beside the span store's `spans`. The store
owns plain records: scalars are columns and every nested part (manifest,
expectations, tokens, cost parts, branch trees) crosses the boundary as JSON
text. `console.evals` maps its models to and from them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    import sqlite3

    from console.store.db import Database

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

BatchState = Literal["queued", "running", "finished", "failed", "cancelled", "skipped"]

_ROW_SQL = """
SELECT i.batch, i.name, i.session_id, i.project_id, i.reused, t.trial_id,
  t.trial_key, t.case_name, t.kind, t.tier, t.trial_index, t.origin_batch,
  t.recorded_at, t.branch_path, o.key, o.topic, o.country, o.seeded,
  o.assistant_models, o.report_ids, o.status, o.passed, o.expectations, o.error,
  o.turns_used, o.bundle_produced, o.runs, o.run_dispatched, o.charts, o.checks,
  o.closure, o.post_result_turns, o.wall_seconds, o.tokens, o.sim_tokens,
  o.assistant_cost, o.judge_tokens, o.metrics, o.judges, o.cost_parts, o.cost_eur
FROM interviews i
JOIN trials t ON t.trial_id = i.trial_id
JOIN outcomes o ON o.trial_id = i.trial_id
"""


class BatchRecord(BaseModel):
    """One batch row; `manifest` is the manifest's JSON text."""

    batch: str
    schedule_id: int | None
    state: BatchState
    reason: str | None
    exit_code: int | None
    stderr_tail: str | None
    aa: bool
    queued_at: datetime | None
    started_at: datetime
    finished_at: datetime | None
    manifest: str
    cost_eur: float | None = None
    cap_eur: float | None = None
    budget_exhausted: bool | None = None
    cap_tokens_spent: int | None = None
    cap_eur_spent: float | None = None
    # The app commit change the batch saw, as JSON text; None when it saw none.
    commit_drift: str | None = None
    # The request frozen at enqueue time; see `BatchRequest`.
    kinds: str | None = None
    tier: str | None = None
    only_names: str | None = None
    trials: int = 1
    until: Literal["bundle", "results"] = "bundle"
    reuse: bool = False
    token_cap: int | None = None
    eur_cap: float | None = None
    trigger: Literal["schedule", "manual"]


class BatchRequest(BaseModel):
    """What to run, frozen onto the batch row when it is enqueued.

    `kinds`, `tier` and `only_names` are comma-separated; `trials` is already
    resolved against the settings.
    """

    schedule_id: int | None = None
    kinds: str | None = None
    tier: str | None = None
    only_names: str | None = None
    trials: int = 1
    until: Literal["bundle", "results"] = "bundle"
    reuse: bool = False
    aa: bool = False
    token_cap: int | None = None
    eur_cap: float | None = None
    trigger: Literal["schedule", "manual"] = "schedule"


class BatchTotals(BaseModel):
    """What a finished batch spent.

    That is the run-cost ledger, the caps ledger and the commit drift (JSON text)
    it saw.
    """

    cost_eur: float | None = None
    cap_eur: float | None = None
    budget_exhausted: bool | None = None
    cap_tokens_spent: int | None = None
    cap_eur_spent: float | None = None
    commit_drift: str | None = None


class Recovery(BaseModel):
    """What a console restart found: batches it failed and batches to requeue."""

    failed: list[tuple[str, int | None]] = Field(default_factory=list)
    queued: list[str] = Field(default_factory=list)


class Membership(BaseModel):
    """One session's eval batch membership: which batch, interview, outcome."""

    batch: str
    interview: str
    status: str


class OutcomeRecord(BaseModel):
    """What one interview leaves behind: its trial, its outcome, its session.

    `branch_path`, `report_ids`, `expectations`, `runs`, `checks`, `tokens`,
    `sim_tokens`, `assistant_cost`, `judge_tokens`, `metrics`, `judges` and
    `cost_parts` are JSON text.
    """

    interview: str
    case_name: str
    kind: str
    tier: str
    trial_key: str | None = None
    trial_index: int
    branch_path: str | None = None
    key: str
    topic: str | None = None
    country: str | None = None
    seeded: bool = False
    # The node -> model map as `pins.models_label` text.
    assistant_models: str | None = None
    session_id: str | None = None
    project_id: str | None = None
    report_ids: str = "[]"
    status: str
    passed: bool | None = None
    expectations: str
    error: str | None = None
    turns_used: int
    bundle_produced: bool = False
    runs: str = "[]"
    run_dispatched: bool = False
    charts: int = 0
    checks: str = "{}"
    closure: str = "satisfied"
    post_result_turns: int = 0
    wall_seconds: float
    tokens: str
    sim_tokens: str
    assistant_cost: str | None = None
    judge_tokens: str
    metrics: str | None = None
    judges: str = "{}"
    cost_parts: str | None = None
    cost_eur: float | None = None


class TrialRecord(OutcomeRecord):
    """A stored `OutcomeRecord` with the batch, trial and reuse it belongs to.

    A reused interview carries the original trial's results and `reused=True`;
    `origin_batch` is the batch the trial ran in.
    """

    batch: str
    trial_id: str
    origin_batch: str
    recorded_at: datetime
    reused: bool = False


def _stamp(moment: datetime) -> str:
    """Return a fixed-width UTC string, so text comparison orders like time."""
    return moment.astimezone(UTC).strftime(_TIME_FORMAT)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, _TIME_FORMAT).replace(tzinfo=UTC)


def _opt(text: str | None) -> datetime | None:
    return None if text is None else _parse(text)


def _to_batch_record(raw: sqlite3.Row) -> BatchRecord:
    return BatchRecord(
        batch=raw["batch"],
        schedule_id=raw["schedule_id"],
        state=raw["state"],
        reason=raw["reason"],
        exit_code=raw["exit_code"],
        stderr_tail=raw["stderr_tail"],
        aa=bool(raw["aa"]),
        queued_at=_opt(raw["queued_at"]),
        started_at=_parse(raw["started_at"]),
        finished_at=_opt(raw["finished_at"]),
        manifest=raw["manifest"],
        cost_eur=raw["cost_eur"],
        cap_eur=raw["cap_eur"],
        budget_exhausted=(
            None if raw["budget_exhausted"] is None else bool(raw["budget_exhausted"])
        ),
        cap_tokens_spent=raw["cap_tokens_spent"],
        cap_eur_spent=raw["cap_eur_spent"],
        commit_drift=raw["commit_drift"],
        kinds=raw["kinds"],
        tier=raw["tier"],
        only_names=raw["only_names"],
        trials=raw["trials"],
        until=raw["until"],
        reuse=bool(raw["reuse"]),
        token_cap=raw["token_cap"],
        eur_cap=raw["eur_cap"],
        trigger=raw["trigger"],
    )


def _to_record(raw: sqlite3.Row) -> TrialRecord:
    return TrialRecord(
        batch=raw["batch"],
        interview=raw["name"],
        case_name=raw["case_name"],
        kind=raw["kind"],
        tier=raw["tier"],
        trial_index=raw["trial_index"],
        trial_id=raw["trial_id"],
        trial_key=raw["trial_key"],
        origin_batch=raw["origin_batch"],
        recorded_at=_parse(raw["recorded_at"]),
        branch_path=raw["branch_path"],
        key=raw["key"],
        topic=raw["topic"],
        country=raw["country"],
        seeded=bool(raw["seeded"]),
        assistant_models=raw["assistant_models"],
        report_ids=raw["report_ids"],
        status=raw["status"],
        passed=None if raw["passed"] is None else bool(raw["passed"]),
        expectations=raw["expectations"],
        error=raw["error"],
        turns_used=raw["turns_used"],
        bundle_produced=bool(raw["bundle_produced"]),
        runs=raw["runs"],
        run_dispatched=bool(raw["run_dispatched"]),
        charts=raw["charts"],
        checks=raw["checks"],
        closure=raw["closure"],
        post_result_turns=raw["post_result_turns"],
        wall_seconds=raw["wall_seconds"],
        tokens=raw["tokens"],
        sim_tokens=raw["sim_tokens"],
        assistant_cost=raw["assistant_cost"],
        judge_tokens=raw["judge_tokens"],
        metrics=raw["metrics"],
        judges=raw["judges"],
        cost_parts=raw["cost_parts"],
        cost_eur=raw["cost_eur"],
        reused=bool(raw["reused"]),
        session_id=raw["session_id"],
        project_id=raw["project_id"],
    )


class BatchStore:
    """Batches, trials, interviews and outcomes in the shared database."""

    def __init__(self, db: Database) -> None:
        self._lock = db.lock
        self._conn = db.conn

    def start_batch(
        self, batch: str, manifest: str, started_at: datetime, *, aa: bool = False
    ) -> None:
        """Record the batch with its manifest JSON (replacing an earlier start).

        A batch started without being enqueued first counts as manual.
        """
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO batches (batch, manifest, started_at, aa, trigger) "
                "VALUES (?, ?, ?, ?, 'manual') "
                "ON CONFLICT(batch) DO UPDATE SET manifest = excluded.manifest, "
                "started_at = excluded.started_at, finished_at = NULL, "
                "aa = excluded.aa",
                (batch, manifest, _stamp(started_at), int(aa)),
            )

    def finish_batch(
        self, batch: str, at: datetime, totals: BatchTotals | None = None
    ) -> None:
        """Stamp the finish and write what the batch spent onto its row."""
        totals = totals or BatchTotals()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE batches SET finished_at = ?, "
                "state = CASE WHEN state = 'running' THEN 'finished' ELSE state END, "
                "cost_eur = ?, cap_eur = ?, budget_exhausted = ?, "
                "cap_tokens_spent = ?, cap_eur_spent = ?, commit_drift = ? "
                "WHERE batch = ?",
                (
                    _stamp(at),
                    totals.cost_eur,
                    totals.cap_eur,
                    (
                        None
                        if totals.budget_exhausted is None
                        else int(totals.budget_exhausted)
                    ),
                    totals.cap_tokens_spent,
                    totals.cap_eur_spent,
                    totals.commit_drift,
                    batch,
                ),
            )

    def record(
        self, batch: str, record: OutcomeRecord, *, at: datetime | None = None
    ) -> str:
        """Write the trial, its interview row and its outcome; return the trial id.

        Recording an interview again replaces what it recorded before.
        """
        trial_id = uuid4().hex
        recorded = _stamp(at or datetime.now(UTC))
        with self._lock, self._conn:
            self._drop_interview(batch, record.interview)
            self._conn.execute(
                "INSERT INTO trials (trial_id, trial_key, case_name, kind, tier, "
                "trial_index, origin_batch, recorded_at, branch_path) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trial_id,
                    record.trial_key,
                    record.case_name,
                    record.kind,
                    record.tier,
                    record.trial_index,
                    batch,
                    recorded,
                    record.branch_path,
                ),
            )
            self._conn.execute(
                "INSERT INTO interviews (batch, name, session_id, project_id, "
                "trial_id, reused) VALUES (?, ?, ?, ?, ?, 0)",
                (
                    batch,
                    record.interview,
                    record.session_id,
                    record.project_id,
                    trial_id,
                ),
            )
            self._conn.execute(
                "INSERT INTO outcomes (trial_id, key, topic, country, seeded, "
                "assistant_models, report_ids, status, passed, expectations, error, "
                "turns_used, bundle_produced, runs, run_dispatched, charts, checks, "
                "closure, post_result_turns, wall_seconds, tokens, sim_tokens, "
                "assistant_cost, judge_tokens, metrics, judges, cost_parts, cost_eur) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trial_id,
                    record.key,
                    record.topic,
                    record.country,
                    int(record.seeded),
                    record.assistant_models,
                    record.report_ids,
                    record.status,
                    None if record.passed is None else int(record.passed),
                    record.expectations,
                    record.error,
                    record.turns_used,
                    int(record.bundle_produced),
                    record.runs,
                    int(record.run_dispatched),
                    record.charts,
                    record.checks,
                    record.closure,
                    record.post_result_turns,
                    record.wall_seconds,
                    record.tokens,
                    record.sim_tokens,
                    record.assistant_cost,
                    record.judge_tokens,
                    record.metrics,
                    record.judges,
                    record.cost_parts,
                    record.cost_eur,
                ),
            )
        return trial_id

    def record_tree(
        self, batch: str, case_name: str, trial_index: int, tree: str
    ) -> None:
        """Store a persona's branch tree for one trial, replacing an earlier one."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO branch_trees "
                "(batch, case_name, trial_index, tree) VALUES (?, ?, ?, ?)",
                (batch, case_name, trial_index, tree),
            )

    def trees(self, batch: str) -> list[tuple[str, int, str]]:
        """Return the batch's branch trees as `(case_name, trial_index, tree JSON)`."""
        with self._lock:
            raws = self._conn.execute(
                "SELECT case_name, trial_index, tree FROM branch_trees "
                "WHERE batch = ? ORDER BY case_name, trial_index",
                (batch,),
            ).fetchall()
        return [(raw["case_name"], raw["trial_index"], raw["tree"]) for raw in raws]

    def record_reused(self, batch: str, interview: str, trial: TrialRecord) -> None:
        """Record an interview of `batch` that ran nothing and points at `trial`."""
        with self._lock, self._conn:
            own = self._conn.execute(
                "SELECT 1 FROM interviews "
                "WHERE batch = ? AND name = ? AND trial_id = ?",
                (batch, interview, trial.trial_id),
            ).fetchone()
            if own is not None:
                return
            self._drop_interview(batch, interview)
            self._conn.execute(
                "INSERT INTO interviews (batch, name, session_id, project_id, "
                "trial_id, reused) VALUES (?, ?, NULL, ?, ?, 1)",
                (batch, interview, trial.project_id, trial.trial_id),
            )

    def _drop_interview(self, batch: str, interview: str) -> None:
        """Forget an interview's earlier record. The caller holds the lock.

        Its trial goes with it unless another interview still points at it.
        """
        previous = self._conn.execute(
            "SELECT trial_id, reused FROM interviews WHERE batch = ? AND name = ?",
            (batch, interview),
        ).fetchone()
        if previous is None:
            return
        self._conn.execute(
            "DELETE FROM interviews WHERE batch = ? AND name = ?", (batch, interview)
        )
        trial_id = previous["trial_id"]
        if previous["reused"]:
            return
        still_used = self._conn.execute(
            "SELECT 1 FROM interviews WHERE trial_id = ? LIMIT 1", (trial_id,)
        ).fetchone()
        if still_used is None:
            self._conn.execute("DELETE FROM outcomes WHERE trial_id = ?", (trial_id,))
            self._conn.execute("DELETE FROM trials WHERE trial_id = ?", (trial_id,))

    def find_trial(self, trial_key: str, since: datetime) -> TrialRecord | None:
        """Return the newest `trial_key` trial at or after `since` that actually ran.

        `infra` and cap-skipped `budget` trials are not reusable.

        Returned as the row of the interview that ran it, not a reuse of it.
        """
        with self._lock:
            raw = self._conn.execute(
                f"{_ROW_SQL} WHERE t.trial_key = ? AND t.recorded_at >= ? "
                "AND o.status NOT IN ('infra', 'budget') AND i.reused = 0 "
                "ORDER BY t.recorded_at DESC LIMIT 1",
                (trial_key, _stamp(since)),
            ).fetchone()
        return None if raw is None else _to_record(raw)

    def trial_for_session(self, session_id: str) -> TrialRecord | None:
        """Return the newest trial row whose interview ran `session_id`."""
        with self._lock:
            raw = self._conn.execute(
                f"{_ROW_SQL} WHERE i.session_id = ? "
                "ORDER BY t.recorded_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return None if raw is None else _to_record(raw)

    def membership(self) -> dict[str, Membership]:
        """Each recorded session's batch, interview and status."""
        with self._lock:
            raws = self._conn.execute(
                "SELECT i.batch, i.name, i.session_id, o.status FROM interviews i "
                "JOIN outcomes o ON o.trial_id = i.trial_id "
                "WHERE i.session_id IS NOT NULL"
            ).fetchall()
        return {
            raw["session_id"]: Membership(
                batch=raw["batch"], interview=raw["name"], status=raw["status"]
            )
            for raw in raws
        }

    def rows(self, batch: str) -> list[TrialRecord]:
        """Every interview of `batch`, by case then trial index."""
        with self._lock:
            raws = self._conn.execute(
                f"{_ROW_SQL} WHERE i.batch = ? "
                "ORDER BY t.case_name, t.trial_index, i.name",
                (batch,),
            ).fetchall()
        return [_to_record(raw) for raw in raws]

    def enqueue(
        self, batch: str, request: BatchRequest, at: datetime, manifest: str
    ) -> None:
        """Enqueue a `queued` row.

        It carries the frozen request and a placeholder manifest the worker later
        replaces.
        """
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO batches (batch, manifest, started_at, state, "
                "schedule_id, aa, queued_at, kinds, tier, only_names, trials, "
                "until, reuse, token_cap, eur_cap, trigger) "
                "VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    batch,
                    manifest,
                    _stamp(at),
                    request.schedule_id,
                    int(request.aa),
                    _stamp(at),
                    request.kinds,
                    request.tier,
                    request.only_names,
                    request.trials,
                    request.until,
                    int(request.reuse),
                    request.token_cap,
                    request.eur_cap,
                    request.trigger,
                ),
            )

    def record_skipped(
        self,
        batch: str,
        schedule_id: int | None,
        reason: str,
        at: datetime,
        manifest: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO batches (batch, manifest, started_at, finished_at, "
                "state, schedule_id, reason, queued_at, trigger) "
                "VALUES (?, ?, ?, ?, 'skipped', ?, ?, ?, 'schedule')",
                (
                    batch,
                    manifest,
                    _stamp(at),
                    _stamp(at),
                    schedule_id,
                    reason,
                    _stamp(at),
                ),
            )

    def set_state(
        self,
        batch: str,
        state: BatchState,
        *,
        reason: str | None = None,
        exit_code: int | None = None,
        stderr_tail: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE batches SET state = ?, reason = COALESCE(?, reason), "
                "exit_code = COALESCE(?, exit_code), "
                "stderr_tail = COALESCE(?, stderr_tail) WHERE batch = ?",
                (state, reason, exit_code, stderr_tail, batch),
            )

    def set_stderr_tail(self, batch: str, stderr_tail: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE batches SET stderr_tail = ? WHERE batch = ?",
                (stderr_tail, batch),
            )

    def batch_rows(
        self, schedule_id: int | None = None, limit: int = 100
    ) -> list[BatchRecord]:
        """Batches newest first, optionally of one schedule."""
        where = "" if schedule_id is None else "WHERE schedule_id = ? "
        args: tuple[Any, ...] = (
            (limit,) if schedule_id is None else (schedule_id, limit)
        )
        with self._lock:
            raws = self._conn.execute(
                f"SELECT * FROM batches {where}"  # noqa: S608
                "ORDER BY COALESCE(queued_at, started_at) DESC, batch DESC LIMIT ?",
                args,
            ).fetchall()
        return [_to_batch_record(raw) for raw in raws]

    def batch_row(self, batch: str) -> BatchRecord | None:
        with self._lock:
            raw = self._conn.execute(
                "SELECT * FROM batches WHERE batch = ?", (batch,)
            ).fetchone()
        return None if raw is None else _to_batch_record(raw)

    def previous_batch(self, batch: str) -> BatchRecord | None:
        """Return the newest finished batch of the same schedule started before `batch`.

        Falls back to the same tier without a schedule; None for a skipped or
        queued `batch`.
        """
        source = self.batch_row(batch)
        if source is None or source.state in ("queued", "skipped"):
            return None
        match, arg = (
            ("schedule_id = ?", source.schedule_id)
            if source.schedule_id is not None
            else ("tier IS ?", source.tier)
        )
        with self._lock:
            raw = self._conn.execute(
                f"SELECT * FROM batches WHERE state = 'finished' AND {match} "  # noqa: S608
                "AND started_at < ? AND batch != ? "
                "ORDER BY started_at DESC, batch DESC LIMIT 1",
                (arg, _stamp(source.started_at), batch),
            ).fetchone()
        return None if raw is None else _to_batch_record(raw)

    def active(self) -> list[BatchRecord]:
        """Return the running batch first, then the queued ones in queue order."""
        with self._lock:
            raws = self._conn.execute(
                "SELECT * FROM batches WHERE state IN ('running', 'queued') "
                "ORDER BY state = 'running' DESC, queued_at, batch"
            ).fetchall()
        return [_to_batch_record(raw) for raw in raws]

    def recorded_count(self, batch: str) -> int:
        """How many interviews `batch` has recorded so far."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT COUNT(*) FROM interviews WHERE batch = ?", (batch,)
            ).fetchone()
        return int(raw[0])

    def last_finished_with_tier(self, tier: str) -> BatchRecord | None:
        """Return the newest finished batch with an interview whose trial has `tier`."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT b.* FROM batches b WHERE b.state = 'finished' AND EXISTS ("
                "SELECT 1 FROM interviews i JOIN trials t ON t.trial_id = i.trial_id "
                "WHERE i.batch = b.batch AND t.tier = ?) "
                "ORDER BY b.started_at DESC, b.batch DESC LIMIT 1",
                (tier,),
            ).fetchone()
        return None if raw is None else _to_batch_record(raw)

    def finished_aa(self) -> list[BatchRecord]:
        """Finished A/A batches, newest first."""
        with self._lock:
            raws = self._conn.execute(
                "SELECT * FROM batches WHERE state = 'finished' AND aa = 1 "
                "ORDER BY started_at DESC, batch DESC"
            ).fetchall()
        return [_to_batch_record(raw) for raw in raws]

    def case_rows(self, case_key: str, batches: int = 50) -> list[TrialRecord]:
        """Return a case's interviews and branch leaves (`key+...`) in recent batches.

        The newest `batches` batches come newest first. Limiting by batch keeps every
        returned batch whole.
        """
        prefix = f"{case_key}+"
        match = "(t.case_name = ? OR substr(t.case_name, 1, length(?)) = ?)"
        with self._lock:
            raws = self._conn.execute(
                f"{_ROW_SQL} JOIN batches b ON b.batch = i.batch "  # noqa: S608
                f"WHERE {match} AND i.batch IN ("
                "SELECT nb.batch FROM batches nb WHERE EXISTS ("
                "SELECT 1 FROM interviews i JOIN trials t ON t.trial_id = i.trial_id "
                f"WHERE i.batch = nb.batch AND {match}) "
                "ORDER BY nb.started_at DESC, nb.batch DESC LIMIT ?) "
                "ORDER BY b.started_at DESC, i.batch DESC, t.case_name, "
                "t.trial_index, i.name",
                (case_key, prefix, prefix, case_key, prefix, prefix, batches),
            ).fetchall()
        return [_to_record(raw) for raw in raws]

    def latest_trees(self, case_key: str) -> tuple[str, list[tuple[int, str]]] | None:
        """Return the newest batch's branch trees of `case_key`.

        The shape is `(batch, [(trial_index, tree JSON)])`.
        """
        with self._lock:
            head = self._conn.execute(
                "SELECT bt.batch FROM branch_trees bt "
                "JOIN batches b ON b.batch = bt.batch WHERE bt.case_name = ? "
                "ORDER BY b.started_at DESC, bt.batch DESC LIMIT 1",
                (case_key,),
            ).fetchone()
            if head is None:
                return None
            raws = self._conn.execute(
                "SELECT trial_index, tree FROM branch_trees "
                "WHERE batch = ? AND case_name = ? ORDER BY trial_index",
                (head[0], case_key),
            ).fetchall()
        return head[0], [(raw["trial_index"], raw["tree"]) for raw in raws]

    def last_finished_manifest(self, schedule_id: int) -> str | None:
        """Return the manifest JSON of the schedule's latest finished batch."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT manifest FROM batches WHERE schedule_id = ? "
                "AND state = 'finished' ORDER BY finished_at DESC LIMIT 1",
                (schedule_id,),
            ).fetchone()
        return None if raw is None else str(raw[0])

    def last_queued_at(self, schedule_id: int) -> datetime | None:
        """When the schedule last got a batch row, of any state."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT MAX(COALESCE(queued_at, started_at)) FROM batches "
                "WHERE schedule_id = ?",
                (schedule_id,),
            ).fetchone()
        return _opt(raw[0])

    def recover(self) -> Recovery:
        """Fail the `running` batches and list the `queued` ids."""
        with self._lock, self._conn:
            failed = self._conn.execute(
                "SELECT batch, schedule_id FROM batches WHERE state = 'running'"
            ).fetchall()
            self._conn.execute(
                "UPDATE batches SET state = 'failed', reason = 'console restarted' "
                "WHERE state = 'running'"
            )
            raws = self._conn.execute(
                "SELECT batch FROM batches WHERE state = 'queued' "
                "ORDER BY COALESCE(queued_at, started_at), batch"
            ).fetchall()
        return Recovery(
            failed=[(raw[0], raw[1]) for raw in failed],
            queued=[raw[0] for raw in raws],
        )

    def expired_interviews(self, cutoff: datetime) -> list[TrialRecord]:
        """Run interviews with a project or session, older than `cutoff`."""
        with self._lock:
            raws = self._conn.execute(
                f"{_ROW_SQL} WHERE i.reused = 0 AND i.deleted_at IS NULL "
                "AND (i.project_id IS NOT NULL OR i.session_id IS NOT NULL) "
                "AND t.recorded_at < ? ORDER BY t.recorded_at, i.name",
                (_stamp(cutoff),),
            ).fetchall()
        return [_to_record(raw) for raw in raws]

    def mark_deleted(self, batch: str, interview: str, at: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE interviews SET deleted_at = ? WHERE batch = ? AND name = ?",
                (_stamp(at), batch, interview),
            )
