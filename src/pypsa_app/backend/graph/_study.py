"""Field models and conditions the study's node files share."""

from pydantic import Field, field_validator

from contextgraph import Facts, StepView
from pypsa_app.backend.graph._watch import Watching
from pypsa_app.backend.services.study.topics import topic_tiles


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
    def _a_tile(cls, topic: str | None) -> str | None:
        if topic is not None and topic not in {t.id for t in topic_tiles()}:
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


def run_settled(_view: StepView, facts: Facts) -> bool:
    """Whether a submitted run of the open study has a verdict."""
    return bool(facts["run_settled"])
