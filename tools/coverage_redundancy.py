"""Find tests whose coverage other tests already provide, and diff two coverage runs.

Usage: `uv run python -m tools.coverage_redundancy <collect|analyze|compare>`.
Not part of the default pytest run.
"""

import argparse
import ast
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import coverage
from coverage import CoverageData

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = Path(".pytest_cache/d/redundancy")
OUTCOMES_ENV = "COVERAGE_REDUNDANCY_OUTCOMES"
SCHEMA_VERSION = 7
MAX_COVERED_BY = 5
# Longest prefix wins.
AREAS = {
    "tests/backend/api": "api",
    "tests/backend/services": "services",
    "tests/backend": "backend-rest",
    "tests/boundedyaml": "leaf",
    "tests/runner": "runner",
    "tests/worker": "worker",
    "tests/recordstats": "leaf",
    "tests/contextgraph": "leaf",
    "tests/knowledge": "leaf",
}

Arc = tuple[int, int]


@dataclass
class Candidate:
    test_id: str
    area: str
    lines: int
    covered_by: list[str]


@dataclass
class Analysis:
    baseline: dict[str, Any]
    candidates: list[Candidate]


@dataclass
class Lost:
    lines: list[int]
    arcs: list[Arc]


_outcomes: dict[str, dict[str, str]] = {}
_state: dict[str, Any] = {"path": None}


def pytest_configure(config: Any) -> None:
    path = os.environ.get(OUTCOMES_ENV)
    if path and not hasattr(config, "workerinput"):
        _state["path"] = Path(path)
        _outcomes.clear()


def pytest_runtest_logreport(report: Any) -> None:
    if _state["path"] is None:
        return
    outcome = report.outcome
    if hasattr(report, "wasxfail"):
        outcome = "xfailed"
    _outcomes.setdefault(report.nodeid, {})[report.when] = outcome


def _final_outcome(phases: dict[str, str]) -> str:
    if all(phases.get(w) == "passed" for w in ("setup", "call", "teardown")):
        return "passed"
    values = set(phases.values())
    for name in ("failed", "xfailed", "skipped"):
        if name in values:
            return name
    return "failed"


def pytest_sessionfinish() -> None:
    path = _state["path"]
    if path is None:
        return
    lines = [f"{n}\t{_final_outcome(p)}" for n, p in sorted(_outcomes.items())]
    path.write_text("".join(f"{line}\n" for line in lines))


def collect(
    out_dir: Path,
    pytest_args: list[str],
    *,
    label: str,
    workers: str = "auto",
    cwd: Path = REPO_ROOT,
) -> int:
    """Run one pytest slice with per-test coverage contexts; return its exit code."""
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "root.txt").write_text(str(cwd.resolve()))
    env = {
        **os.environ,
        "PYPSA_APP_TEST_BACKENDS": "sqlite",
        "COVERAGE_FILE": str(out_dir / f".coverage.{label}"),
        OUTCOMES_ENV: str(out_dir / f"outcomes.{label}.txt"),
        "PYTHONPATH": str(REPO_ROOT),
    }
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "--cov",
        "--cov-branch",
        "--cov-context=test",
        "--cov-report=",
        "-p",
        "tools.coverage_redundancy",
        "-n",
        workers,
        *pytest_args,
    ]
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, env=env, check=False
    ).returncode


@contextlib.contextmanager
def _chdir(path: Path) -> Iterator[None]:
    old = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


def _root_of(out_dir: Path) -> Path:
    marker = out_dir / "root.txt"
    return Path(marker.read_text()) if marker.exists() else Path.cwd()


def _relative(path: str, root: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return Path(path).as_posix()


def _combine(out_dir: Path, root: Path) -> Path:
    pieces = sorted(
        str(p)
        for p in out_dir.glob(".coverage.*")
        if not p.name.endswith(("-journal", "-wal", "-shm"))
    )
    if not pieces:
        msg = f"no .coverage.* slices in {out_dir}"
        raise SystemExit(msg)
    combined = out_dir / ".coverage"
    combined.unlink(missing_ok=True)
    with _chdir(root):
        cov = coverage.Coverage(
            data_file=str(combined), config_file=str(root / "pyproject.toml")
        )
        cov.combine(pieces, keep=True)
        cov.save()
    return combined


def _read_outcomes(out_dir: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in sorted(out_dir.glob("outcomes.*.txt")):
        for line in path.read_text().splitlines():
            node, _, outcome = line.partition("\t")
            if node:
                result[node] = outcome
    return result


def _read_arcs(
    combined: Path, root: Path
) -> tuple[dict[str, set[tuple[str, Arc]]], set[tuple[str, Arc]]]:
    """Return the `|run` arcs per test id and the arcs of the empty context."""
    con = sqlite3.connect(combined)
    try:
        version = con.execute("select version from coverage_schema").fetchone()[0]
        if version != SCHEMA_VERSION:
            msg = f"coverage schema {version}, this tool reads {SCHEMA_VERSION}"
            raise SystemExit(msg)
        has_arcs = con.execute(
            "select value from meta where key = 'has_arcs'"
        ).fetchone()
        if not has_arcs or has_arcs[0] != "1":
            msg = "coverage data has no branch data; collect with --cov-branch"
            raise SystemExit(msg)
        files = {
            i: _relative(p, root) for i, p in con.execute("select id, path from file")
        }
        contexts = dict(con.execute("select id, context from context"))
        per_test: dict[str, set[tuple[str, Arc]]] = defaultdict(set)
        shared: set[tuple[str, Arc]] = set()
        for file_id, ctx_id, a, b in con.execute(
            "select file_id, context_id, fromno, tono from arc"
        ):
            ctx = contexts[ctx_id]
            item = (files[file_id], (a, b))
            if ctx == "":
                shared.add(item)
            elif ctx.endswith("|run"):
                per_test[ctx[: -len("|run")]].add(item)
    finally:
        con.close()
    return per_test, shared


def _area(test_id: str) -> str:
    path = test_id.split("::", 1)[0]
    best = ""
    for prefix in AREAS:
        if (path == prefix or path.startswith(prefix + "/")) and len(prefix) > len(
            best
        ):
            best = prefix
    return AREAS[best] if best else "other"


def _span(test_id: str, root: Path, cache: dict[str, ast.Module | None]) -> int:
    path, *scope = test_id.split("::")
    name = scope[-1].split("[", 1)[0]
    if path not in cache:
        try:
            cache[path] = ast.parse((root / path).read_text())
        except (OSError, SyntaxError):
            cache[path] = None
    node: Any = cache[path]
    if node is None:
        return 1
    for part in [*scope[:-1], name]:
        node = next(
            (
                n
                for n in ast.iter_child_nodes(node)
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                and n.name == part
            ),
            None,
        )
        if node is None:
            return 1
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    return node.end_lineno - first + 1


def _greedy_cover(
    arcs: set[tuple[str, Arc]],
    index: dict[tuple[str, Arc], list[str]],
    me: str,
) -> list[str]:
    remaining = set(arcs)
    gain: dict[str, set[tuple[str, Arc]]] = defaultdict(set)
    for arc in arcs:
        for t in index[arc]:
            if t != me:
                gain[t].add(arc)
    chosen: list[str] = []
    while remaining:
        best = max(gain, key=lambda t: (len(gain[t] & remaining), t), default=None)
        if best is None or not gain[best] & remaining:
            break
        chosen.append(best)
        remaining -= gain[best]
    return chosen


def _baseline(combined: Path, root: Path, out_dir: Path) -> dict[str, Any]:
    report = out_dir / "baseline-coverage.json"
    with _chdir(root):
        cov = coverage.Coverage(
            data_file=str(combined), config_file=str(root / "pyproject.toml")
        )
        cov.load()
        cov.json_report(outfile=str(report))
        sources = [Path(s).name for s in cov.config.source or []]
    raw = json.loads(report.read_text())
    report.unlink()

    def entry(stmts: int, cov_lines: int, branches: int, cov_branches: int) -> dict:
        return {
            "statements": stmts,
            "covered_lines": cov_lines,
            "branches": branches,
            "covered_branches": cov_branches,
            "percent_lines": round(100 * cov_lines / stmts, 2) if stmts else 100.0,
            "percent_branches": (
                round(100 * cov_branches / branches, 2) if branches else 100.0
            ),
        }

    files: dict[str, dict] = {}
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for name, data in raw["files"].items():
        rel = _relative(name, root)
        s = data["summary"]
        row = [
            s["num_statements"],
            s["covered_lines"],
            s.get("num_branches", 0),
            s.get("covered_branches", 0),
        ]
        files[rel] = entry(*row)
        package = next((p for p in Path(rel).parts if p in sources), "other")
        for i, v in enumerate(row):
            totals[package][i] += v
    return {
        "packages": {p: entry(*t) for p, t in sorted(totals.items())},
        "files": dict(sorted(files.items())),
    }


def _baseline_md(baseline: dict[str, Any]) -> str:
    rows = [
        "| package | stmts | covered | lines % | branches | covered | branches % |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    rows.extend(
        f"| {p} | {e['statements']} | {e['covered_lines']} | {e['percent_lines']} "
        f"| {e['branches']} | {e['covered_branches']} | {e['percent_branches']} |"
        for p, e in baseline["packages"].items()
    )
    return "# Baseline coverage\n\n" + "\n".join(rows) + "\n"


def _fmt_cover(covered_by: list[str]) -> str:
    return ", ".join(t if t.startswith("+") else f"`{t}`" for t in covered_by)


def _candidates_md(candidates: list[Candidate]) -> str:
    by_area: dict[str, list[Candidate]] = defaultdict(list)
    for c in candidates:
        by_area[c.area].append(c)
    out = [
        "# Redundancy candidates",
        "",
        "Nominations are independent: deleting one candidate can un-nominate its twin.",
        "",
        "| area | candidates | candidate lines |",
        "|---|---:|---:|",
    ]
    out.extend(
        f"| {a} | {len(cs)} | {sum(c.lines for c in cs)} |"
        for a in [*dict.fromkeys(AREAS.values()), "other"]
        for cs in [by_area.get(a, [])]
    )
    for area, cs in sorted(by_area.items()):
        out += ["", f"## {area}", "", "| test | lines | covered by |", "|---|---:|---|"]
        out.extend(
            f"| `{c.test_id}` | {c.lines} | {_fmt_cover(c.covered_by)} |" for c in cs
        )
    return "\n".join(out) + "\n"


def analyze(out_dir: Path) -> Analysis:
    """Combine the slices in `out_dir` and write the baseline and candidate reports."""
    out_dir = out_dir.resolve()
    root = _root_of(out_dir)
    combined = _combine(out_dir, root)
    outcomes = _read_outcomes(out_dir)
    per_test, shared = _read_arcs(combined, root)

    passed = {t: arcs for t, arcs in per_test.items() if outcomes.get(t) == "passed"}
    index: dict[tuple[str, Arc], list[str]] = defaultdict(list)
    for t, arcs in passed.items():
        for arc in arcs:
            index[arc].append(t)

    nominated: dict[str, list[str]] = {}
    for t, arcs in sorted(passed.items()):
        mine = {a for a in arcs if a not in shared}
        if all(len(index[a]) > 1 for a in mine):
            chosen = _greedy_cover(mine, index, t)
            nominated[t] = (
                chosen
                if len(chosen) <= MAX_COVERED_BY
                else [*chosen[:MAX_COVERED_BY], f"+{len(chosen) - MAX_COVERED_BY} more"]
            )

    cases: dict[str, list[str]] = defaultdict(list)
    for t in outcomes:
        cases[t.split("[", 1)[0]].append(t)
    cache: dict[str, ast.Module | None] = {}
    candidates: list[Candidate] = []
    for base, ids in cases.items():
        hit = sorted(t for t in ids if t in nominated)
        if not hit:
            continue
        whole = len(hit) == len(ids) and any("[" in t for t in ids)
        span = _span(base, root, cache)
        for n, t in enumerate(hit):
            lines = (span if n == 0 else 0) if whole else 1 if "[" in t else span
            candidates.append(Candidate(t, _area(t), lines, nominated[t]))

    baseline = _baseline(combined, root, out_dir)
    (out_dir / "baseline.json").write_text(json.dumps(baseline, indent=2) + "\n")
    (out_dir / "baseline.md").write_text(_baseline_md(baseline))
    (out_dir / "candidates.json").write_text(
        json.dumps([asdict(c) for c in candidates], indent=2) + "\n"
    )
    (out_dir / "candidates.md").write_text(_candidates_md(candidates))
    return Analysis(baseline, candidates)


def compare(old: Path, new: Path) -> dict[str, Lost]:
    """Per source file, the lines and arcs measured in `old` but not in `new`."""
    old_root = _root_of(old.resolve().parent)
    new_root = _root_of(new.resolve().parent)
    old_data = CoverageData(basename=str(old))
    old_data.read()
    new_data = CoverageData(basename=str(new))
    new_data.read()
    # Runs from separate worktrees measure different absolute paths, so match
    # files by their root-relative path and keep the measured name for lookups.
    new_files = {_relative(n, new_root): n for n in new_data.measured_files()}
    lost: dict[str, Lost] = {}
    for name in sorted(old_data.measured_files()):
        rel = _relative(name, old_root)
        old_lines = set(old_data.lines(name) or ())
        old_arcs = set(old_data.arcs(name) or ())
        new_name = new_files.get(rel)
        if new_name is not None:
            new_lines = set(new_data.lines(new_name) or ())
            new_arcs = set(new_data.arcs(new_name) or ())
        else:
            new_lines, new_arcs = set(), set()
        lines, arcs = sorted(old_lines - new_lines), sorted(old_arcs - new_arcs)
        if lines or arcs:
            lost[rel] = Lost(lines, arcs)
    return lost


def _ranges(numbers: Sequence[int]) -> str:
    out: list[str] = []
    start = prev = None
    for n in [*numbers, None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            out.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = n
    return ", ".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    extra: list[str] = []
    if "--" in args:
        cut = args.index("--")
        args, extra = args[:cut], args[cut + 1 :]
    parser = argparse.ArgumentParser(prog="coverage_redundancy")
    sub = parser.add_subparsers(dest="command", required=True)
    p_collect = sub.add_parser("collect", help="run one pytest slice")
    p_collect.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p_collect.add_argument("--label", default="all")
    p_collect.add_argument("--workers", default="auto")
    p_analyze = sub.add_parser("analyze", help="combine slices, write reports")
    p_analyze.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p_compare = sub.add_parser("compare", help="diff two combined data files")
    p_compare.add_argument("old", type=Path)
    p_compare.add_argument("new", type=Path)
    ns = parser.parse_args(args)

    if ns.command == "collect":
        return collect(ns.out, extra, label=ns.label, workers=ns.workers)
    if ns.command == "analyze":
        result = analyze(ns.out)
        print(f"{len(result.candidates)} candidates; reports in {ns.out}")  # noqa: T201
        return 0
    lost = compare(ns.old, ns.new)
    for name, item in lost.items():
        print(f"{name}: lines {_ranges(item.lines) or '-'}; {len(item.arcs)} arcs")  # noqa: T201
    return 1 if lost else 0


if __name__ == "__main__":
    sys.exit(main())
