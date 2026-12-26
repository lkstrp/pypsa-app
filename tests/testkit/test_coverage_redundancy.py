"""The coverage redundancy tool, run against a planted tree in `tmp_path`."""

import json
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest

from tools.coverage_redundancy import (
    Analysis,
    _read_arcs,
    analyze,
    collect,
    compare,
    main,
)

# One worker collects the planted runs once for every test that reads them.
pytestmark = pytest.mark.xdist_group("coverage-redundancy")

_PYPROJECT = """\
[project]
name = "planted"
version = "0"

[tool.pytest.ini_options]
pythonpath = ["."]

[tool.coverage.run]
source = ["pkg"]
branch = true
"""

_MOD = """\
def f():
    return 1


def g():
    x = 2
    return x
"""

_TESTS = """\
import pytest
from pkg.mod import f, g


def test_narrow():
    f()


def test_wide():
    f()
    g()


def test_skips_midway():
    f()
    pytest.skip("not today")


@pytest.mark.skip(reason="never runs")
def test_marked_skip():
    f()
"""

_G_LINES = [6, 7]


def _plant(root: Path) -> Path:
    (root / "pkg").mkdir()
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text(_PYPROJECT)
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "mod.py").write_text(_MOD)
    (root / "tests" / "test_planted.py").write_text(_TESTS)
    return root


@dataclass(frozen=True)
class _Run:
    out: Path
    analysis: Analysis

    @property
    def data(self) -> Path:
        return self.out / ".coverage"


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, _Run]:
    """Collect and analyze each run once; `analyze` also writes the `.coverage` file."""
    root = _plant(tmp_path_factory.mktemp("planted"))
    out: dict[str, _Run] = {}
    for label, args in {
        "full": [],
        "narrowed": ["-k", "not test_wide"],
    }.items():
        out_dir = root / f"out-{label}"
        out_dir.mkdir()
        code = collect(out_dir, args, label=label, workers="0", cwd=root)
        assert code == 0
        out[label] = _Run(out_dir, analyze(out_dir))
    return out


def test_only_the_covered_test_is_nominated_with_its_cover(
    runs: dict[str, _Run],
) -> None:
    # The wide test covers more than the others and the skipped ones never count.
    [narrow] = runs["full"].analysis.candidates
    assert narrow.test_id.endswith("::test_narrow")
    assert [t.split("::")[-1] for t in narrow.covered_by] == ["test_wide"]
    assert narrow.area == "other"
    assert narrow.lines == 2


def test_baseline_has_package_and_file_entries(runs: dict[str, _Run]) -> None:
    out = runs["full"].out
    baseline = json.loads((out / "baseline.json").read_text())
    assert "pkg" in baseline["packages"]
    assert "pkg/mod.py" in baseline["files"]
    assert (out / "baseline.md").exists()
    assert (out / "candidates.md").exists()
    assert (out / "candidates.json").exists()


def test_compare_reports_the_lines_only_the_old_run_measured(
    runs: dict[str, _Run],
) -> None:
    lost = compare(runs["full"].data, runs["narrowed"].data)
    assert lost["pkg/mod.py"].lines == _G_LINES


def test_compare_cli_exit_codes(
    runs: dict[str, _Run], capsys: pytest.CaptureFixture[str]
) -> None:
    full, narrowed = runs["full"].data, runs["narrowed"].data
    assert main(["compare", str(full), str(narrowed)]) == 1
    assert capsys.readouterr().out.startswith("pkg/mod.py: lines 6-7; ")
    assert main(["compare", str(full), str(full)]) == 0
    assert capsys.readouterr().out == ""


def test_line_only_data_is_rejected(runs: dict[str, _Run], tmp_path: Path) -> None:
    lines_only = tmp_path / ".coverage"
    shutil.copy(runs["full"].data, lines_only)
    with sqlite3.connect(lines_only) as con:
        con.execute("update meta set value = '0' where key = 'has_arcs'")
    with pytest.raises(SystemExit, match="no branch data"):
        _read_arcs(lines_only, tmp_path)


def test_candidates_summary_lists_every_area(runs: dict[str, _Run]) -> None:
    md = (runs["full"].out / "candidates.md").read_text()
    for area in ("api", "services", "backend-rest", "runner", "worker", "leaf"):
        assert f"| {area} | 0 | 0 |" in md
    assert "## api" not in md


def test_compare_matches_files_across_worktrees(
    runs: dict[str, _Run], tmp_path_factory: pytest.TempPathFactory
) -> None:
    root = _plant(tmp_path_factory.mktemp("other-worktree"))
    out_dir = root / "out-full"
    out_dir.mkdir()
    assert collect(out_dir, [], label="full", workers="0", cwd=root) == 0
    analyze(out_dir)
    assert compare(runs["full"].data, out_dir / ".coverage") == {}
