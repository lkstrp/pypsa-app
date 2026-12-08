"""The chart presets against the preset ids the shipped topics deliver."""

from knowledge import Registry, default_root
from pypsa_app.backend.services.charts.presets import PRESETS


def cited_ids() -> set[str]:
    registry = Registry.open(default_root())
    return {
        deliverable.preset
        for model in registry.ids()
        for topic in registry.knowledge(model).topics()
        for deliverable in topic.deliverables
        if deliverable.preset is not None
    }


def test_every_cited_preset_id_is_a_preset() -> None:
    assert cited_ids() <= set(PRESETS)


def test_every_preset_is_cited_by_a_topic() -> None:
    # the prompt reaches compare presets by name; topics do not cite them
    cited = {i for i, p in PRESETS.items() if p.source != "compare"}
    assert cited <= cited_ids()
