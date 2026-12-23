"""The general study topics a study can start on."""

from __future__ import annotations

from pypsa_app.backend.workflows.profile import knowledge_for


def topic_ids() -> set[str]:
    """Return the id of every general topic card, empty with none."""
    return {topic.id for topic in knowledge_for(None).topics()}
