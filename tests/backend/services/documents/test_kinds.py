"""Each kind's body, empty body and check."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.documents import (
    MapSpec,
    ReportBody,
    TableBody,
)
from pypsa_app.backend.schemas.limits import DOCUMENT_TEXT_MAX
from pypsa_app.backend.schemas.tables import FileRowsQuery, FileTable
from pypsa_app.backend.services.documents.kinds import KINDS, checked_body
from tests.support.documents import compare_body, table_body
from tests.support.maps import map_layer


def test_the_registry_holds_the_four_kinds() -> None:
    assert set(KINDS) == {"report", "map", "chart", "table"}
    assert [k for k, v in KINDS.items() if v.slugged] == ["report"]


def test_report_and_map_have_an_empty_body_and_a_chart_has_none() -> None:
    report, map_ = KINDS["report"].empty, KINDS["map"].empty
    assert report is not None
    assert map_ is not None
    assert report() == ReportBody(markdown="")
    assert map_() == MapSpec(version=1)
    assert KINDS["chart"].empty is None


def test_a_report_over_the_limit_is_refused() -> None:
    checked_body("report", {"markdown": "x" * DOCUMENT_TEXT_MAX})

    with pytest.raises(UnprocessableError, match="markdown"):
        checked_body("report", {"markdown": "x" * (DOCUMENT_TEXT_MAX + 1)})


def test_a_map_with_a_duplicate_layer_is_refused() -> None:
    spec = MapSpec(version=1, layers=[map_layer(), map_layer()])

    with pytest.raises(UnprocessableError, match="duplicate"):
        KINDS["map"].check(spec)


def test_a_chart_the_source_cannot_draw_is_refused() -> None:
    KINDS["chart"].check(compare_body())

    with pytest.raises(UnprocessableError, match="facet"):
        KINDS["chart"].check(compare_body(facet="value"))


def test_a_chart_and_a_table_derive_a_name_from_the_definition() -> None:
    assert KINDS["chart"].derived_name(compare_body()) == "Capex"
    assert KINDS["report"].derived_name(ReportBody(markdown="# T")) is None
    assert KINDS["map"].derived_name(MapSpec(version=1)) is None
    assert KINDS["table"].derived_name(table_body("opex")) == "Opex"


def test_a_table_its_file_cannot_answer_is_refused() -> None:
    query = FileRowsQuery(columns=["a", "a"])
    definition = FileTable(source="table", query=query, files=["a.csv"])

    KINDS["table"].check(table_body())

    assert KINDS["table"].empty is None
    with pytest.raises(UnprocessableError, match="twice"):
        KINDS["table"].check(TableBody(definition=definition))
