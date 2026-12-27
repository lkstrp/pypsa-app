"""The stateless table rules, what is refused unread, and the title."""

import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.tables import TableDefinition
from pypsa_app.backend.services.tables.render import check_table, table_title

_PARSE = TypeAdapter(TableDefinition).validate_python


def _file(path: str, **query: object) -> TableDefinition:
    return _PARSE({"source": "table", "files": [path], "query": query})


def test_a_variable_passes_for_netcdf_and_not_for_csv() -> None:
    check_table(_file("a/x.nc", variable="cf", reduce={"time": "mean"}))

    with pytest.raises(UnprocessableError, match="NetCDF"):
        check_table(_file("a/x.csv", variable="cf"))


@pytest.mark.parametrize(
    ("definition", "title"),
    [
        (
            {
                "source": "statistics",
                "networks": ["n.record"],
                "query": {"metric": "installed_capacity"},
            },
            "Installed capacity",
        ),
        ({"source": "table", "files": ["a/x.csv"], "query": {}}, "x.csv"),
        (
            {"source": "table", "files": ["a/x.nc"], "query": {"variable": "cf"}},
            "cf",
        ),
    ],
    ids=["statistic", "file", "variable"],
)
def test_the_title_names_the_statistic_or_the_data(
    definition: dict, title: str
) -> None:
    assert table_title(_PARSE(definition)) == title
