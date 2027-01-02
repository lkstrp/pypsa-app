"""The stateless table rules, what is refused unread, and the title."""

from pathlib import Path

import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.tables import TableDefinition
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.tables.render import (
    _render,
    _statistics,
    check_table,
    table_title,
)
from tests.backend.services.charts.helpers import (
    bound_over,
    file_bound,
    stores_record,
)
from tests.support.memo_cache import installed_memo_cache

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


def test_a_table_leaves_out_an_unlimited_store_and_says_so(tmp_path: Path) -> None:
    record = stores_record(tmp_path / "a", co2=float("inf"), gas=500.0, H2=50.0)
    definition = _PARSE(
        {
            "source": "statistics",
            "networks": ["a"],
            "query": {
                "metric": "optimal_capacity",
                "groupby": ["carrier"],
                "storage": True,
            },
        }
    )
    table = _statistics(definition, bound_over("records", {"a": record}))
    assert dict(table.rows) == {"gas": 500.0, "H2": 50.0}
    assert table.notes == ["co2 has no limit and is left out"]


def test_two_projects_with_the_same_file_each_draw_their_own_table(
    tmp_path: Path,
) -> None:
    path = tmp_path / "x.csv"
    path.write_text("name,cost\nwind,10\n")
    definition = _file("x.csv")
    cache.lru.reset()
    with installed_memo_cache() as memo:
        for project_id in ("a", "b", "a", "b"):
            bound = file_bound({"x.csv": path}, project_id)
            assert _render(definition, bound).rows == [["wind", 10]]
    assert len(memo.written) == len(set(memo.written)) == 2
