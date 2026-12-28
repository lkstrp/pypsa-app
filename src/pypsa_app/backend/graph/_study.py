"""Field models and conditions the study's node files share."""

from pydantic import Field, field_validator

from contextgraph import Facts, StepView
from pypsa_app.backend.graph._watch import Watching
from pypsa_app.backend.services.study.facts import takes_change_path
from pypsa_app.backend.services.study.topics import topic_ids


class StudyStart(Watching):
    """What a study starts from: the topic picked and what was settled before."""

    topic: str | None = Field(
        default=None, description="The id of the topic card the user picked, if any."
    )
    settled: str | None = Field(
        default=None,
        description="One paragraph on what the user and the assistant already settled.",
    )

    @field_validator("topic")
    @classmethod
    def _a_topic_card(cls, topic: str | None) -> str | None:
        if topic is not None and topic not in topic_ids():
            msg = f"topic {topic!r} is not a topic card id"
            raise ValueError(msg)
        return topic


class SettledRun(Watching):
    """The run whose verdict the results stage reads."""

    run_id: str


class StudyOutcome(Watching):
    """Where a study stands as the user leaves it or closes it."""

    study_id: str | None = None
    result_run_id: str | None = None
    verdict: str | None = None
    summary: str | None = Field(
        default=None, description="A short account of where the study stands."
    )


def specs_ready(_view: StepView, facts: Facts) -> bool:
    """Whether the open study's specs pass the pre-bundle check."""
    return bool(facts["specs_ready"])


def change_ready(_view: StepView, facts: Facts) -> bool:
    """Whether the specs pass and the study takes the change path."""
    return specs_ready(_view, facts) and takes_change_path(
        study_controls=bool(facts["study_controls"]),
        exec_available=bool(facts["exec_available"]),
    )


def bundle_ready(_view: StepView, facts: Facts) -> bool:
    """Whether the specs pass and the study takes the bundle path."""
    return specs_ready(_view, facts) and not change_ready(_view, facts)


def run_settled(_view: StepView, facts: Facts) -> bool:
    """Whether a submitted run of the open study has a verdict."""
    return bool(facts["run_settled"])


def came_by_change(_view: StepView, facts: Facts) -> bool:
    """Whether the open study's latest run came through the change stage."""
    return facts["study_path"] == "change"


def came_by_bundle(_view: StepView, facts: Facts) -> bool:
    """Whether the open study's latest run came through the bundle stage."""
    return facts["study_path"] == "bundle"
