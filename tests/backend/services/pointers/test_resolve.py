"""One resolver for a document, board figure or report chart address."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.directive import chart_directive, leaf_line
from pypsa_app.backend.schemas.documents import ChartBody, ReportBody
from pypsa_app.backend.services import boards, pointers
from pypsa_app.backend.services.charts.registry import title_of
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from tests.support.chart_world import FOLDED, SHOWN, ChartWorld
from tests.support.documents import add_report, compare_body
from tests.support.users import editor_access

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentResponse
    from pypsa_app.backend.schemas.pointers import ResolvedChart


class World(ChartWorld):
    """A solved record with an editor and a viewer on its project."""

    def __init__(self, db: Session) -> None:
        super().__init__(db)
        self.viewer = editor_access(self.project, role=ProjectRole.VIEWER)

    def chart(
        self, name: str = "Capex", body: ChartBody | None = None
    ) -> DocumentResponse:
        return documents.create(
            self.db, self.access, "chart", name, body or compare_body()
        )

    def charts_of(self, *lines: str) -> str:
        """The address of the charts in a report `rep` holding `lines`."""
        return f"{self.report(*lines, name='rep')}#charts/"

    def resolve(self, text: str, **kw: bool) -> ResolvedChart:
        return pointers.resolve_chart(self.db, self.viewer, Address.parse(text), **kw)


@pytest.fixture
def world(db: Session) -> World:
    return World(db)


def test_a_document_resolves_to_its_newest_version(world: World) -> None:
    body = compare_body().model_copy(update={"caption": "Per network"})
    made = world.chart(body=body)

    chart = world.resolve(f"chart:{made.id}")

    assert chart.model_dump(exclude={"definition"}) == {
        "address": f"chart:{made.id}",
        "place": None,
        "document_id": made.id,
        "version": 1,
        "newest": 1,
        "pinned": False,
        "listed": True,
        "title": "Capex",
        "caption": "Per network",
        "frame": {},
    }
    assert chart.definition == body.definition


def test_a_pinned_address_keeps_its_version_after_a_later_save(world: World) -> None:
    first = compare_body().model_copy(update={"caption": "first"})
    made = world.chart(body=first)
    second = compare_body().model_copy(update={"caption": "second"})
    documents.save(world.db, world.access, made.id, version=1, body=second)

    chart = world.resolve(f"chart:{made.id}@1")

    assert chart.address == f"chart:{made.id}@1"
    assert (chart.version, chart.newest, chart.pinned) == (1, 2, True)
    assert chart.caption == "first"


@pytest.mark.parametrize("pin", ["", "@1"])
def test_a_document_id_written_another_way_is_cited_canonically(
    world: World, pin: str
) -> None:
    made = world.chart()

    for spelled in (str(made.id).upper(), made.id.hex):
        assert world.resolve(f"chart:{spelled}{pin}").address == f"chart:{made.id}{pin}"


def test_a_version_beyond_the_newest_is_refused_with_the_newest(world: World) -> None:
    made = world.chart()

    with pytest.raises(NotFoundError, match="the newest is 1"):
        world.resolve(f"chart:{made.id}@2")


def test_a_deleted_document_is_named_as_deleted(world: World) -> None:
    made = world.chart()
    documents.delete(world.db, world.access, made.id)

    with pytest.raises(NotFoundError, match="chart shown here was deleted"):
        world.resolve(f"chart:{made.id}")


@pytest.mark.parametrize("text", ["foo:x", "map:x", "report:x", "stage:x#results/e"])
def test_a_surface_without_charts_is_refused_with_the_chart_forms(
    world: World, text: str
) -> None:
    with pytest.raises(UnprocessableError, match=r"names no chart.*chart:<id>"):
        world.resolve(text)


# A slot the network board starts without.
HIDDEN = "emissions"


def test_an_unadjusted_recipe_slot_resolves_without_a_document(world: World) -> None:
    figure = world.figure(SHOWN)
    address = f"network:{world.path}#results/{SHOWN}"

    chart = world.resolve(address)

    assert chart.model_dump(exclude={"definition"}) == {
        "address": address,
        "place": address,
        "document_id": None,
        "version": None,
        "newest": None,
        "pinned": False,
        "listed": True,
        "title": figure.title,
        "caption": figure.gist,
        "frame": {},
    }
    assert chart.definition == figure.definition


def test_a_placed_row_resolves_to_the_document_it_points_to(world: World) -> None:
    definition = world.figure(FOLDED).definition.model_copy(update={"fold": 3})
    place, address = world.placed(fold=3)

    chart = world.resolve(place)

    assert (chart.address, chart.place) == (address, place)
    assert f"chart:{chart.document_id}" == address
    assert (chart.version, chart.newest, chart.pinned) == (1, 1, False)
    assert chart.title == world.figure(place.rsplit("/", 1)[1]).title
    assert chart.definition == definition


@pytest.mark.parametrize(
    "spell",
    [
        lambda path: f"./{path}",
        lambda path: f"{path}/",
        lambda path: path.replace("/", "//"),
    ],
    ids=["dot", "trailing-slash", "double-slash"],
)
def test_a_network_path_written_another_way_reads_the_same_board(
    world: World, spell: Callable[[str], str]
) -> None:
    definition = world.figure(FOLDED).definition.model_copy(update={"fold": 3})
    made = world.chart(body=ChartBody(definition=definition))
    slot = boards.address_of("results", world.path, FOLDED)
    boards.point_at(world.db, world.access, slot, made.id)
    world.db.commit()

    chart = world.resolve(f"network:{spell(world.path)}#results/{FOLDED}")

    assert (chart.address, chart.place) == (
        f"chart:{made.id}",
        f"network:{world.path}#results/{FOLDED}",
    )
    assert chart.definition == definition


def test_a_hidden_slot_is_refused_unless_drawn_hidden(world: World) -> None:
    address = f"network:{world.path}#results/{HIDDEN}"

    with pytest.raises(UnprocessableError, match="hidden"):
        world.resolve(address)

    chart = world.resolve(address, draw_hidden=True)
    assert (chart.address, chart.document_id) == (address, None)
    assert chart.title
    assert chart.definition.source


def test_an_unknown_item_is_refused_with_the_ids_on_the_board(world: World) -> None:
    with pytest.raises(NotFoundError, match=f"Entries on it: .*{SHOWN}"):
        world.resolve(f"network:{world.path}#results/nope", draw_hidden=True)


def test_an_unknown_section_is_refused_with_the_valid_ones(world: World) -> None:
    with pytest.raises(
        UnprocessableError, match="figures live in network:<id>#results"
    ):
        world.resolve(f"network:{world.path}#compare/{SHOWN}")


@pytest.mark.parametrize("tail", ["", "#results"])
def test_a_board_address_without_an_item_is_refused(world: World, tail: str) -> None:
    with pytest.raises(UnprocessableError, match="names no chart"):
        world.resolve(f"network:{world.path}{tail}")


def cite(address: str, directive_id: str = "c1", **frame: str) -> str:
    return leaf_line("chart", {"address": address, "id": directive_id, **frame})


def test_a_report_chart_resolves_to_the_document_its_directive_cites(
    world: World,
) -> None:
    body = compare_body().model_copy(update={"caption": "Per network"})
    made = world.chart(body=body)
    charts = world.charts_of(
        cite(f"chart:{made.id}", "other"),
        cite(f"chart:{made.id}", title="Where it goes", width="half"),
    )

    chart = world.resolve(f"{charts}c1")

    assert chart.model_dump(exclude={"definition"}) == {
        "address": f"chart:{made.id}",
        "place": f"{charts}c1",
        "document_id": made.id,
        "version": 1,
        "newest": 1,
        "pinned": False,
        "listed": True,
        "title": "Where it goes",
        "caption": "Per network",
        "frame": {"title": "Where it goes", "width": "half"},
    }
    assert chart.definition == body.definition


def test_a_report_chart_keeps_the_pin_of_its_directive(world: World) -> None:
    made = world.chart()
    second = compare_body().model_copy(update={"caption": "second"})
    documents.save(world.db, world.access, made.id, version=1, body=second)
    charts = world.charts_of(cite(f"chart:{made.id}@1"))

    chart = world.resolve(f"{charts}c1")

    assert chart.address == f"chart:{made.id}@1"
    assert (chart.version, chart.newest, chart.pinned) == (1, 2, True)


def test_a_report_named_by_slug_answers_with_its_id(world: World) -> None:
    made = world.chart()
    charts = world.charts_of(cite(f"chart:{made.id}"))

    assert world.resolve("report:rep#charts/c1").place == f"{charts}c1"


def test_a_report_chart_reads_the_newest_report_version(world: World) -> None:
    first, second = world.chart("First"), world.chart("Second")
    report = add_report(
        world.db, world.access.project, markdown=cite(f"chart:{first.id}")
    )
    documents.save(
        world.db,
        world.access,
        report.id,
        version=1,
        body=ReportBody(markdown=cite(f"chart:{second.id}")),
    )

    assert world.resolve(f"report:{report.id}#charts/c1").title == "Second"


def test_a_report_chart_citing_a_hidden_slot_keeps_it_when_drawn_hidden(
    world: World,
) -> None:
    slot = f"network:{world.path}#results/{HIDDEN}"
    charts = world.charts_of(cite(slot))

    with pytest.raises(UnprocessableError, match="hidden"):
        world.resolve(f"{charts}c1")

    chart = world.resolve(f"{charts}c1", draw_hidden=True)
    assert (chart.address, chart.place) == (slot, f"{charts}c1")
    assert chart.document_id is None


def test_an_inline_directive_resolves_to_its_own_definition(world: World) -> None:
    definition = compare_body().definition
    line = chart_directive(definition, {"caption": "Inline"})
    # past the service, which would turn the line into a citation
    report = store.add(
        world.db,
        world.access.project.id,
        "report",
        "Raw",
        ReportBody(markdown=line.replace("{", '{id="c1" ', 1)),
        author_id=None,
    )
    world.db.commit()
    charts = f"report:{report.id}#charts/"

    chart = world.resolve(f"{charts}c1")

    assert (chart.address, chart.place) == (f"{charts}c1", f"{charts}c1")
    assert (chart.document_id, chart.version, chart.newest) == (None, None, None)
    assert (chart.listed, chart.pinned) == (True, False)
    assert chart.title == title_of(definition)
    assert (chart.caption, chart.frame) == ("Inline", {"caption": "Inline"})
    assert chart.definition == definition


def test_a_report_chart_citing_a_report_chart_is_refused(world: World) -> None:
    charts = world.charts_of(
        cite("report:rep#charts/c2"), cite("report:rep#charts/c1", "c2")
    )

    with pytest.raises(UnprocessableError, match="cites another report's chart"):
        world.resolve(f"{charts}c1")


def test_an_unknown_directive_id_is_refused_with_the_ids_there_are(
    world: World,
) -> None:
    made = world.chart()
    charts = world.charts_of(
        cite(f"chart:{made.id}", "c1"), cite(f"chart:{made.id}", "c2")
    )

    with pytest.raises(NotFoundError, match=r"no chart 'zz'.*c1, c2"):
        world.resolve(f"{charts}zz")


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_a_directive_in_a_code_fence_is_not_found(world: World, fence: str) -> None:
    made = world.chart()
    inside = cite(f"chart:{made.id}", "quoted")
    charts = world.charts_of(
        f"{fence}markdown\n{inside}\n```x\n{fence}",
        cite(f"chart:{made.id}", "live"),
    )

    assert world.resolve(f"{charts}live").document_id == made.id
    with pytest.raises(NotFoundError, match="no chart 'quoted'"):
        world.resolve(f"{charts}quoted")


def test_a_report_chart_names_a_deleted_document_as_deleted(world: World) -> None:
    made = world.chart()
    charts = world.charts_of(cite(f"chart:{made.id}"))
    documents.delete(world.db, world.access, made.id)

    with pytest.raises(NotFoundError, match="chart shown here was deleted"):
        world.resolve(f"{charts}c1")


def test_a_deleted_report_is_not_called_a_chart(world: World) -> None:
    with pytest.raises(NotFoundError, match="document this points to was deleted"):
        world.resolve(f"report:{uuid.uuid4()}#charts/c1")


def test_an_unknown_report_is_refused(world: World) -> None:
    with pytest.raises(NotFoundError, match="No report 'nope'"):
        world.resolve("report:nope#charts/c1")
