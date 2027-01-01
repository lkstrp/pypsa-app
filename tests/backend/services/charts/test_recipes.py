"""The recipe registry's invariants and the multi-network recipes."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest

from knowledge import Registry, default_root
from pypsa_app.backend.agent import charts_tools
from pypsa_app.backend.schemas.charts import TableData
from pypsa_app.backend.services.charts.recipes import (
    ComparedMember,
    NetworkSet,
    RunSubject,
    recipe,
    recipes,
)
from pypsa_app.backend.services.charts.recipes.table import NETWORKS, TABLE
from tests.backend.services.charts.helpers import charger_record, render_payload
from tests.recordstats.fixtures import group_of
from tests.support.catalogue import make

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("comparison")

SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLACEHOLDERS = NetworkSet(("a", "b"))
# Time-resolved statistics a chart draws for one network at a time.
ONE_NETWORK = {"dispatch-weeks", "bus-price-duration", "price-heatmap"}
# The `comparison` fixture has no heat or hydrogen bus: the chart draws, empty.
LACKS_CARRIER = {"compare-heat-supply", "compare-hydrogen-balance"}
CITED = [
    "capacity-mix",
    "compare-system-cost",
    "dispatch-weeks",
    "marginal-prices",
    "bus-price-duration",
    "price-heatmap",
]


def _topics():
    registry = Registry.open(default_root())
    for model in registry.ids():
        yield from registry.knowledge(model).topics()


def _key(built):
    assert not isinstance(built, str), built
    query = built.query.model_dump(mode="json", exclude_unset=True)
    return (built.source, built.form, json.dumps(query, sort_keys=True))


def _shape(r, subject):
    built = r.build(subject)
    assert not isinstance(built, str), r.slug
    return (
        built.source,
        built.form,
        built.query.model_dump(mode="json", exclude_unset=True),
    )


def test_there_are_nineteen_multi_network_recipes() -> None:
    assert [r.slug for r in recipes("networks")][:6] == CITED
    assert len(recipes("networks")) == 19
    assert all(r.subject == "networks" for r in NETWORKS)


def test_slugs_are_unique_and_hyphenated() -> None:
    registry = Registry.open(default_root())
    slugs = [r.slug for r in TABLE] + ["card-figure"]
    for model in registry.ids():
        files = registry.knowledge(model).input_files()
        slugs += [slot.slug for file in files for slot in file.board]
    assert len(slugs) == len(set(slugs))
    assert all(SLUG.match(s) for s in slugs), slugs


def test_the_file_defaults_are_tried_in_order() -> None:
    assert [r.slug for r in recipes("file")] == [
        "file-grid",
        "file-raster",
        "file-polygons",
        "file-points",
        "file-lines",
        "file-bars",
    ]


def test_every_cited_slug_resolves() -> None:
    cited = {d.recipe for t in _topics() for d in t.deliverables if d.recipe}
    assert set(CITED) <= cited
    for slug in cited:
        assert recipe(slug).subject == "networks", slug


def test_no_multi_network_recipe_repeats_a_compare_recipe() -> None:
    members = [
        ComparedMember(
            f"runs/{n}.nc",
            n,
            None,
            None,
            make(atmosphere="co2", storage_carriers=["battery"]),
        )
        for n in "ab"
    ]
    compare = {_key(r.build(RunSubject(tuple(members)))) for r in recipes("run")}
    ours = {_key(r.build(PLACEHOLDERS)) for r in NETWORKS}

    assert None not in compare
    assert not ours & compare


def test_each_role_is_a_sentence_of_what_it_shows() -> None:
    assert all(r.role for r in NETWORKS)


@pytest.mark.parametrize("r", NETWORKS, ids=lambda r: r.slug)
def test_every_multi_network_recipe_renders_on_the_comparison_fixture(
    r, stats_fixtures: FixtureStore
) -> None:
    f = stats_fixtures.get("comparison")
    count = 1 if r.slug in ONE_NETWORK else len(f.networks)
    networks, records = f.networks[:count], f.records[:count]
    source, form, query = _shape(r, NetworkSet(tuple(networks)))
    payload = render_payload(source, query, records, networks, form)

    assert isinstance(payload.data, TableData)
    if r.slug not in LACKS_CARRIER:
        assert payload.data.rows


def test_the_curtailment_recipe_counts_generators_only(tmp_path: Path) -> None:
    record = charger_record(tmp_path / "a")
    ids, records = ["a", "b"], [record, record]
    source, form, query = _shape(recipe("compare-curtailment"), PLACEHOLDERS)

    drawn = render_payload(source, query, records, ids, form).data
    assert drawn.columns == ["network", "carrier", "value"]
    assert {(n, c): pytest.approx(v) for n, c, v in drawn.rows} == {
        ("a", "wind"): 96.0,
        ("b", "wind"): 96.0,
    }

    asked = {"metric": "curtailment", "by": "carrier"}
    unfiltered = render_payload("compare", asked, records, ids, "stacked").data
    links = [v for _, c, v in unfiltered.rows if c == "BEV charger"]
    assert links == pytest.approx([3596.0, 3596.0])


def test_a_networks_recipe_lists_its_paths() -> None:
    built = recipe("capacity-mix").build(NetworkSet(("x", "y")))

    assert built.networks == ["x", "y"]


def test_the_compare_reference_lists_the_thirteen_compare_recipes() -> None:
    text = charts_tools.reference_text("compare")
    lines = [ln for ln in text.splitlines() if ln.startswith("- ") and "source=" in ln]

    assert len(lines) == 13
    assert all("source=compare" in ln for ln in lines)
    assert any(ln.startswith("- compare-heat-supply: ") for ln in lines)
