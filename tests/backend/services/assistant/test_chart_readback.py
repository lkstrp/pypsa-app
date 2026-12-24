"""`read_chart_action` reads the chart an address shows back for the agent."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.boards import PlaceDefinition
from pypsa_app.backend.schemas.charts import StatisticsChart
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    parse_chart_directives,
    set_directive_id,
)
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.assistant import chart_readback
from pypsa_app.backend.services.documents import service
from tests.support.documents import add_report
from tests.support.networks import add_example_record
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.services.access.policy import Access

NETWORK = "results/a.record"


def _definition(metric: str = "optimal_capacity", **extra: Any) -> StatisticsChart:
    return StatisticsChart.model_validate(
        {
            "source": "statistics",
            "form": "bar",
            "query": {"metric": metric},
            "networks": [NETWORK],
            **extra,
        }
    )


class _World:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.user: User = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.access: Access = editor_access(self.project, self.user)

    def chart(self, definition: StatisticsChart) -> Any:
        """An unlisted chart document, as drawing in chat stores one."""
        return service.create(
            self.db,
            self.access,
            "chart",
            "Capacity",
            ChartBody(definition=definition),
            listed=False,
        )

    def read(self, address: str) -> dict[str, Any]:
        return chart_readback.read_chart_action(self.db, self.access, address)


@pytest.fixture
def world(engine_db: Session) -> _World:
    return _World(engine_db)


def test_a_chat_chart_reads_back_at_its_pinned_version(world: _World) -> None:
    drawn = world.chart(_definition())
    service.save(
        world.db,
        world.access,
        drawn.id,
        version=1,
        body=ChartBody(definition=_definition("curtailment")),
    )

    result = world.read(f"chart:{drawn.id}@1")

    assert StatisticsChart.model_validate(result.pop("definition")) == _definition()
    assert result == {
        "address": f"chart:{drawn.id}@1",
        "place": None,
        "version": 1,
        "newest": 2,
        "title": "Capacity",
        "caption": None,
        "frame": {},
        "directive": f'::chart{{address="chart:{drawn.id}@1"}}',
    }


def test_style_and_echarts_read_back_unchanged(world: _World) -> None:
    extra = {"style": {"colors": {"wind": "blue"}}, "echarts": {"grid": {"top": 40}}}
    drawn = world.chart(_definition(**extra))

    result = world.read(f"chart:{drawn.id}")

    assert StatisticsChart.model_validate(result["definition"]) == _definition(**extra)


MARKDOWN = (
    "## One\n\n"
    f"{chart_directive(_definition())}\n\n"
    "## Two\n\n"
    f"{chart_directive(_definition('curtailment'), {'title': 'Second'})}\n"
)


def test_a_report_chart_reads_back_with_the_line_that_names_it(world: _World) -> None:
    report = add_report(world.db, world.project, "Doc", MARKDOWN)
    stored = report.body.markdown.splitlines()[6]
    leaf = parse_chart_directives(stored)[0]

    result = world.read(f"report:{report.slug}#charts/{leaf.attrs['id']}")

    assert result["place"] == f"report:{report.id}#charts/{leaf.attrs['id']}"
    assert result["address"] == leaf.attrs["address"]
    assert result["definition"]["query"]["metric"] == "curtailment"
    assert result["title"] == "Second"
    assert result["frame"] == {"title": "Second"}
    assert result["directive"] == stored


def test_a_definition_a_report_holds_reads_back_with_its_id(world: _World) -> None:
    # The snapshot facet is refused, so the line stays inline.
    line = set_directive_id(chart_directive(_definition(facet="snapshot")), "abc")
    report = add_report(world.db, world.project, "Doc", line)

    result = world.read(f"report:{report.id}#charts/abc")

    assert result["directive"] == line


def test_a_board_figure_reads_back_by_its_address(world: _World) -> None:
    rel = add_example_record(world.project, NETWORK)
    [placed] = boards.place_charts(
        world.db,
        world.access,
        "results",
        rel,
        [PlaceDefinition(definition=_definition(), caption="Cap")],
        None,
    )
    place = f"network:{rel}#results/{placed.entry_id}"

    result = world.read(place)

    assert result["place"] == place
    assert result["address"] == f"chart:{placed.document_id}"
    assert result["caption"] == "Cap"
    assert result["definition"]["query"]["metric"] == "optimal_capacity"
    assert result["directive"] == f'::chart{{address="chart:{placed.document_id}"}}'


@pytest.mark.parametrize(
    ("address", "error", "missing"),
    [
        ("chart:{chart}@5", NotFoundError, "names no version; the newest is 1"),
        (
            "chart:00000000-0000-0000-0000-000000000000",
            NotFoundError,
            "chart shown here was deleted",
        ),
        ("report:{report}#charts/nope", NotFoundError, "has no chart 'nope'"),
        (f"network:{NETWORK}#results/nope", NotFoundError, "not on this board"),
        ("call_1", UnprocessableError, "call_1"),
    ],
)
def test_a_stale_address_fails_and_names_what_is_missing(
    world: _World, address: str, error: type[Exception], missing: str
) -> None:
    add_example_record(world.project, NETWORK)
    drawn = world.chart(_definition())
    report = add_report(world.db, world.project)

    with pytest.raises(error, match=missing):
        world.read(address.format(chart=drawn.id, report=report.id))
