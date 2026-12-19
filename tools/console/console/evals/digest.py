"""The batch digest.

It has per-tier pass rates with bootstrap intervals, pass^k, a per-case table,
under a character budget. Pure; modelled on forge's bench digest. It is the
only text a later LLM summary is given.
"""

from __future__ import annotations

import hashlib
import random
from typing import TYPE_CHECKING

from pydantic import BaseModel

from console.evals.gate import GateResult, counted
from console.evals.pins import Pins, models_label
from console.evals.pricing import unpriced_local

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from console.evals.branching import BranchNode
    from console.evals.records import TrialRow
    from console.evals.report import BatchManifest

BUDGET = 20_000
RESAMPLES = 2000
LEVEL = 0.90
_PINS = tuple(Pins.model_fields)
_HEADER = "| case | tier | trials | passes | failed expectations | reused |"
_RULE = "|---|---|---|---|---|---|"
_COUNTS_ONLY = 2
_NOT_FAILED = ("pass", "skipped")
_UNCOUNTED = ("sim-error", "infra", "budget")


def pins_of(manifest: BatchManifest) -> Pins:
    """Return the manifest's pins, with `unknown` for any not yet resolved."""
    pins = dict(_pins(manifest))
    del pins["assistant_models"]
    return Pins(assistant_models=manifest.assistant_models or {}, **pins)


def _pins(manifest: BatchManifest) -> list[tuple[str, str]]:
    return [(name, _pin_text(name, getattr(manifest, name))) for name in _PINS]


def _pin_text(name: str, value: object) -> str:
    if name == "assistant_models":
        return models_label(value or {})  # ty: ignore[invalid-argument-type]
    return str(value or "unknown")


def seed_of(manifest: BatchManifest) -> int:
    """Return the bootstrap seed: the sha256 of the pins and the batch name."""
    parts = [f"{name}={value}" for name, value in _pins(manifest)]
    digest = hashlib.sha256("\n".join([*parts, manifest.batch]).encode())
    return int(digest.hexdigest()[:16], 16)


def interval(
    groups: list[list[float]],
    stat: Callable[[list[float]], float | None],
    seed: int,
) -> tuple[float, float] | None:
    """Return the central `LEVEL` bootstrap interval of `stat` over `groups`.

    `groups` holds one list of trial values per case. Each resample draws cases
    with replacement, then each drawn case's trials with replacement. `None`
    when fewer than 90% of the resamples are defined.
    """
    if not groups:
        return None
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    values = []
    for _ in range(RESAMPLES):
        drawn: list[float] = []
        for group in (rng.choice(groups) for _ in groups):
            drawn += [rng.choice(group) for _ in group]
        value = stat(drawn)
        if value is not None:
            values.append(value)
    if len(values) < 0.9 * RESAMPLES:
        return None
    values.sort()
    count = len(values)
    tail = round((1 - LEVEL) / 2, 9)
    return values[int(tail * count)], values[min(count - 1, int((1 - tail) * count))]


def _rate(outcomes: list[float]) -> float | None:
    return sum(outcomes) / len(outcomes) if outcomes else None


def _pct(value: float) -> str:
    return f"{round(value * 100)}%"


_counted = counted


def by_case(rows: list[TrialRow]) -> dict[str, list[TrialRow]]:
    cases: dict[str, list[TrialRow]] = {}
    for row in rows:
        cases.setdefault(row.case_name, []).append(row)
    return cases


class TierNumbers(BaseModel):
    tier: str
    trials: int
    counted: int
    passed: int
    pass_rate: float | None
    interval: tuple[float, float] | None
    pass_k: float | None
    pass_k_cases: int
    uncounted: dict[str, int]


def tier_numbers(tier: str, rows: list[TrialRow], seed: int) -> TierNumbers:
    """Return the counted rate with its bootstrap interval, pass^k and uncounted trials.

    Uncounted trials are grouped by status; `budget` covers every other uncounted row.
    """
    outcomes = {
        name: [bool(r.passed) for r in group if counted(r)]
        for name, group in by_case(rows).items()
    }
    groups = [[float(o) for o in group] for group in outcomes.values() if group]
    n_counted = sum(len(group) for group in groups)
    passed = sum(sum(group) for group in outcomes.values())
    repeated = [group for group in outcomes.values() if len(group) > 1]
    uncounted = dict.fromkeys(_UNCOUNTED, 0)
    for row in rows:
        if counted(row):
            continue
        key = row.status if row.status in ("sim-error", "infra") else "budget"
        uncounted[key] += 1
    return TierNumbers(
        tier=tier,
        trials=len(rows),
        counted=n_counted,
        passed=int(passed),
        pass_rate=passed / n_counted if n_counted else None,
        interval=interval(groups, _rate, seed),
        pass_k=(sum(all(g) for g in repeated) / len(repeated) if repeated else None),
        pass_k_cases=len(repeated),
        uncounted=uncounted,
    )


def unpriced(manifest: BatchManifest, rows: list[TrialRow]) -> list[str]:
    """Return the resources without a price.

    These are the console's missing sim and judge rates and what the app
    reported across the batch's rows, reused ones included.
    """
    names = set(unpriced_local(pins_of(manifest), manifest.prices))
    for row in rows:
        if row.cost_parts is not None:
            names.update(row.cost_parts.unpriced)
    return sorted(names)


def _walk(node: BranchNode, ids: tuple[str, ...] = ()) -> list[tuple[str, BranchNode]]:
    """Return the leaf, infra and cut nodes under `node`, with `+`-joined path ids."""
    if not node.children and not ids:
        return [("", node)]
    out: list[tuple[str, BranchNode]] = []
    for child in node.children:
        path = (*ids, child.answer)
        if child.children:
            out += _walk(child, path)
        else:
            out.append(("+".join(path), child))
    return out


def _leaf_reasons(nodes: list[BranchNode], rows: list[TrialRow]) -> list[str]:
    """Return why a leaf ended infra.

    That is its infra nodes' reasons, else its uncounted rows' errors (the CLI
    marks rows after the tree is recorded).
    """
    from_rows = [
        r.error or r.status
        if r.status == "infra"
        else f"{r.status}: {r.error}"
        if r.error
        else r.status
        for r in rows
        if r.status in ("infra", "sim-error") and not _counted(r)
    ]
    from_nodes = [
        n.reason or (from_rows[0] if from_rows else "unknown")
        for n in nodes
        if n.state == "infra"
    ]
    return from_nodes or from_rows[:1]


def _branch_block(
    rows: list[TrialRow], trees: Sequence[tuple[str, int, BranchNode]], detail: int
) -> list[str]:
    """Return the `branches:` lines of one tier.

    `detail` 0 lists every leaf, 1 only the leaves that did not pass, 2 only the
    per-persona counts.
    """
    cases = by_case(rows)
    keys = sorted({key for key, _, _ in trees})
    lines: list[str] = []
    for key in keys:
        if not any(name == key or name.startswith(f"{key}+") for name in cases):
            continue
        leaves: dict[str, list[BranchNode]] = {}
        cuts: set[str] = set()
        for tree_key, _, tree in trees:
            if tree_key != key:
                continue
            for path, node in _walk(tree):
                if node.state == "cut":
                    cuts.add(path)
                else:
                    leaves.setdefault(path, []).append(node)

        reasons_of = {
            path: _leaf_reasons(nodes, cases.get(f"{key}+{path}" if path else key, []))
            for path, nodes in leaves.items()
        }
        infra = sum(bool(r) for r in reasons_of.values())
        lines.append(
            f"- {key}: {len(leaves)} leaves run, {infra} infra, {len(cuts)} cut"
        )
        if detail >= _COUNTS_ONLY:
            continue
        for path in sorted(leaves):
            label = path or "trunk"
            reasons = reasons_of[path]
            if reasons:
                lines.append(f"  - {label}: infra: {reasons[0]}")
            name = f"{key}+{path}" if path else key
            outcomes = [bool(r.passed) for r in cases.get(name, []) if _counted(r)]
            ok = bool(outcomes) and all(outcomes)
            if (reasons and not outcomes) or (detail == 1 and ok):
                continue
            verdict = f"pass^{len(outcomes)} {'yes' if ok else 'no'}"
            lines.append(f"  - {label}: {verdict if outcomes else 'no counted trial'}")
    return lines


def _tier_section(
    tier: str,
    rows: list[TrialRow],
    seed: int,
    trees: Sequence[tuple[str, int, BranchNode]] = (),
    detail: int = 0,
) -> list[str]:
    numbers = tier_numbers(tier, rows, seed)
    cases = {
        name: [bool(r.passed) for r in group if _counted(r)]
        for name, group in by_case(rows).items()
    }
    passes = [row for row in rows if _counted(row) and row.passed]
    lines = [f"## {tier}", ""]
    if numbers.pass_rate is not None:
        ivl = numbers.interval
        span = f" [{_pct(ivl[0])}-{_pct(ivl[1])}]" if ivl else ""
        lines.append(
            f"pass rate: {_pct(numbers.pass_rate)}{span} "
            f"({numbers.passed}/{numbers.counted} counted)"
        )
    else:
        lines.append("pass rate: n/a (0 counted)")
    lines.append(f"sim-error: {numbers.uncounted['sim-error']}")
    lines.append(f"infra: {numbers.uncounted['infra']}")
    costs = [r.cost_eur for r in passes if r.cost_eur is not None]
    cost = f"{sum(costs) / len(passes):.2f} EUR" if costs and passes else "n/a"
    lines.append(f"cost per pass: {cost}")
    if numbers.pass_k is not None:
        lines.append(
            f"pass^k: {_pct(numbers.pass_k)} of {numbers.pass_k_cases} cases "
            "with more than one trial"
        )
        repeated = {name: o for name, o in cases.items() if len(o) > 1}
        lines += [
            f"- {name}: pass^{len(o)} {'yes' if all(o) else 'no'}"
            for name, o in sorted(repeated.items())
        ]
    block = _branch_block(rows, trees, detail) if trees else []
    if block:
        lines += ["branches:", *block]
    return lines


class AASplit(BaseModel):
    """Pass rate per half of an A/A batch; `diff` is A minus B."""

    rate_a: float
    rate_b: float
    n_a: int
    n_b: int
    diff: float
    interval: tuple[float, float] | None


def _halves(rows: list[TrialRow]) -> list[tuple[list[bool], list[bool]]]:
    cases: dict[str, tuple[list[bool], list[bool]]] = {}
    for name, group in by_case(rows).items():
        a = [bool(r.passed) for r in group if _counted(r) and r.trial_index % 2 == 1]
        b = [bool(r.passed) for r in group if _counted(r) and r.trial_index % 2 == 0]
        if a or b:
            cases[name] = (a, b)
    return list(cases.values())


def _diff(halves: list[tuple[list[bool], list[bool]]]) -> float | None:
    a = [o for half, _ in halves for o in half]
    b = [o for _, half in halves for o in half]
    if not a or not b:
        return None
    return sum(a) / len(a) - sum(b) / len(b)


def aa_split(rows: list[TrialRow], seed: int) -> AASplit | None:
    """Split the trials into two halves.

    Odd trial indexes are half A, even ones half B; uncounted rows are left
    out. The interval resamples cases, then each case's A and B trials, with
    replacement. `None` when either half has no counted trial.
    """
    halves = _halves(rows)
    diff = _diff(halves)
    if diff is None:
        return None
    a = [o for half, _ in halves for o in half]
    b = [o for _, half in halves for o in half]
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    values = []
    for _ in range(RESAMPLES):
        drawn = []
        for half_a, half_b in (rng.choice(halves) for _ in halves):
            drawn.append(
                (
                    [rng.choice(half_a) for _ in half_a],
                    [rng.choice(half_b) for _ in half_b],
                )
            )
        value = _diff(drawn)
        if value is not None:
            values.append(value)
    ivl = None
    if len(values) >= 0.9 * RESAMPLES:
        values.sort()
        tail = round((1 - LEVEL) / 2, 9)
        ivl = (
            values[int(tail * len(values))],
            values[min(len(values) - 1, int((1 - tail) * len(values)))],
        )
    return AASplit(
        rate_a=sum(a) / len(a),
        rate_b=sum(b) / len(b),
        n_a=len(a),
        n_b=len(b),
        diff=diff,
        interval=ivl,
    )


def _signed(value: float) -> str:
    return f"{round(value * 100):+d} pts"


def _aa_section(rows: list[TrialRow], seed: int) -> list[str]:
    split = aa_split(rows, seed)
    lines = ["## A/A", ""]
    if split is None:
        return [*lines, "n/a (a half has no counted trials)"]
    span = (
        f" [{_signed(split.interval[0])} to {_signed(split.interval[1])}]"
        if split.interval
        else ""
    )
    return [
        *lines,
        f"half A (odd trials): {_pct(split.rate_a)} ({split.n_a} counted)",
        f"half B (even trials): {_pct(split.rate_b)} ({split.n_b} counted)",
        f"difference A-B: {_signed(split.diff)}{span}",
        "noise floor: a change smaller than this interval is not a signal",
    ]


def _gate_line(gate: GateResult) -> str:
    if gate.inert:
        return "gate: inert (k or threshold unset)"
    share = f"{gate.passing}/{gate.cases} cases pass^{gate.k}"
    if gate.cases:
        share += f" ({_pct(gate.passing / gate.cases)})"
    verdict = "failed" if gate.failed else "passed"
    line = (
        f"gate: {share} {'below' if gate.failed else 'at or above'} "
        f"threshold {_pct(gate.threshold or 0)}: {verdict}"
    )
    if gate.short:
        line += f"; fewer than {gate.k} counted trials, left out: " + ", ".join(
            gate.short
        )
    return line


def _failed_names(rows: list[TrialRow]) -> list[str]:
    names: list[str] = []
    for row in rows:
        for exp in row.expectations:
            if exp.result not in _NOT_FAILED and exp.name not in names:
                names.append(exp.name)
    return names


def _case_lines(rows: list[TrialRow], *, names: bool, passing: bool) -> list[str]:
    lines = []
    for case, group in sorted(by_case(rows).items()):
        counted = [r for r in group if _counted(r)]
        passes = sum(bool(r.passed) for r in counted)
        if not passing and counted and passes == len(counted):
            continue
        failed = _failed_names(group)
        cell = (
            ", ".join(failed) if names else (f"{len(failed)} failed" if failed else "")
        )
        reused = "reused" if any(r.reused for r in group) else ""
        tier = group[0].tier
        lines.append(
            f"| {case} | {tier} | {len(group)} | {passes} | {cell} | {reused} |"
        )
    return lines


def _render(head: list[str], table: list[str], cut: int = 0) -> str:
    lines = [*head, "", "## cases", "", _HEADER, _RULE, *table]
    if cut:
        lines.append(f"... {cut} more cases cut")
    return "\n".join(lines) + "\n"


def build(
    manifest: BatchManifest,
    rows: list[TrialRow],
    gate: GateResult,
    trees: Sequence[tuple[str, int, BranchNode]] = (),
) -> str:
    """Return the digest of one batch's rows, shrunk to `BUDGET` in a fixed order.

    The header and the per-tier totals always stay.
    """
    seed = seed_of(manifest)

    def head(detail: int) -> list[str]:
        lines = [
            f"# Digest: {manifest.batch}",
            "",
            "pins: " + " ".join(f"{n}={v}" for n, v in _pins(manifest)),
            f"trials: {len(rows)}",
            "unpriced: " + (", ".join(unpriced(manifest, rows)) or "none"),
            _gate_line(gate),
        ]
        if manifest.commit_drift is not None:
            drift = manifest.commit_drift
            lines.append(f"commit drift: {drift.pinned} -> {drift.seen}")
        if manifest.aa:
            lines += ["", *_aa_section(rows, seed)]
        for tier in sorted({row.tier for row in rows}):
            tier_rows = [r for r in rows if r.tier == tier]
            lines += ["", *_tier_section(tier, tier_rows, seed, trees, detail)]
        return lines

    steps = [(0, True, True), (0, False, True), (0, False, False)]
    steps += [(1, False, False), (_COUNTS_ONLY, False, False)]
    for detail, names, passing in steps:
        text = _render(head(detail), _case_lines(rows, names=names, passing=passing))
        if len(text) <= BUDGET:
            return text
    final = head(_COUNTS_ONLY)
    table = _case_lines(rows, names=False, passing=False)
    total = len(table)
    while table and len(_render(final, table, total - len(table))) > BUDGET:
        table.pop()
    return _render(final, table, total - len(table))
