"""The entries in the repo's `katalog/` folder."""

from pathlib import Path

import pytest

from knowledge import Registry
from pypsa_app.backend.schemas.katalog import parse_source_entry

ROOT = Path(__file__).resolve().parents[2]
ENTRIES = sorted((ROOT / "katalog").glob("*.yaml"))


def test_the_katalog_holds_the_seven_moved_runs() -> None:
    assert {path.stem for path in ENTRIES} >= {
        "eu-power-3h",
        "eu-power-3h-wy2010",
        "eu-power-3h-wy2019",
        "eu-sector-myopic",
        "eu-sector-myopic-wy2010",
        "eu-sector-myopic-wy2019",
        "nwe-power-50",
    }


@pytest.mark.parametrize("path", ENTRIES, ids=lambda path: path.stem)
def test_an_entry_is_self_contained(path: Path) -> None:
    run = parse_source_entry(path.read_text(encoding="utf-8"))
    tree = Registry.open(ROOT / "src" / "knowledge" / "base")
    recipes = {recipe.id for recipe in tree.knowledge(run.model).recipes()}
    year = run.weather_year

    assert run.id == path.stem
    assert set(run.provides) <= recipes
    assert run.config["run"]["name"] == run.id
    assert run.config["snapshots"] == {
        "start": f"{year}-01-01 00:00",
        "end": f"{year}-12-31 23:00",
    }
    assert run.config["atlite"]["default_cutout"] == f"europe-{year}-sarah3-era5"
