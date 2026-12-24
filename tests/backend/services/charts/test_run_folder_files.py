"""filled_files: the input files of a run folder, row by row."""

import shutil
from pathlib import Path

from knowledge import Registry
from pypsa_app.backend.services.charts.recipes import (
    RunFolderSubject,
    filled_files,
    run_folder_outcomes,
)
from tests.support.knowledge import FIXTURE_TREE

# Two rows share one path pattern and differ in their window, as the onshore and
# offshore capacity factors of pypsa-eur do.
CARD = """\
id: factors
title: Factors
files:
- path: resources/{run}/factor_{technology}.nc
  source: grid
  shows: Onshore factor of {technology}.
  question: Onshore?
  query:
    window:
      file: resources/{run}/onshore.geojson
  board:
  - slug: factor-onwind
    title: Onshore wind
    values:
      technology: onwind
- path: resources/{run}/factor_{technology}.nc
  source: grid
  shows: Offshore factor of {technology}.
  question: Offshore?
  query:
    window:
      file: resources/{run}/offshore.geojson
  board:
  - slug: factor-offwind
    title: Offshore wind
    values:
      technology: offwind-ac
"""


def test_a_file_another_row_sharing_the_pattern_claims_is_not_listed_twice(
    tmp_path: Path,
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha" / "inputs" / "factors.yaml").write_text(CARD)
    names = ["factor_offwind-ac.nc", "factor_onwind.nc", "factor_solar.nc"]
    subject = RunFolderSubject(
        "r", Registry.open(root).knowledge("alpha"), lambda _folder: names
    )

    rows = [(f.path, f.question) for f in filled_files(subject) if "factor_" in f.path]

    assert rows == [
        ("resources/r/factor_onwind.nc", "Onshore?"),
        ("resources/r/factor_solar.nc", "Onshore?"),
        ("resources/r/factor_offwind-ac.nc", "Offshore?"),
        ("resources/r/factor_solar.nc", "Offshore?"),
    ]


def test_resolving_the_board_slots_lists_each_folder_once(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha" / "inputs" / "factors.yaml").write_text(CARD)
    listed: list[str] = []

    def list_files(folder: str) -> list[str]:
        listed.append(folder)
        return ["factor_onwind.nc", "onshore.geojson"]

    outcomes = run_folder_outcomes(
        RunFolderSubject("r", Registry.open(root).knowledge("alpha"), list_files)
    )

    assert outcomes.present
    assert listed.count("resources/r") == 1
    assert len(listed) == len(set(listed))
