"""Schemas of a table, a query over networks or an input file drawn as rows."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.schemas.chart_inputs import Filters, ProjectPath, Reduction
from pypsa_app.backend.schemas.charts import MAX_NETWORKS, ChartNetwork
from pypsa_app.backend.schemas.limits import LIST_MAX, Name, PathText
from recordstats import StatisticsParams

MAX_TABLE_ROWS = 1000
MAX_TABLE_COLUMNS = 100


class StatisticsTable(BaseModel):
    """Any statistic over up to eight networks, in long form."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["statistics"]
    query: StatisticsParams
    networks: list[PathText] = Field(min_length=1, max_length=MAX_NETWORKS)


class FileRowsQuery(BaseModel):
    """The rows of a CSV or NetCDF file."""

    model_config = ConfigDict(extra="forbid")

    variable: Name | None = Field(
        default=None,
        min_length=1,
        description="The NetCDF variable; optional when the file has only one.",
    )
    reduce: dict[Name, Reduction] = Field(
        default_factory=dict,
        max_length=LIST_MAX,
        description="Per NetCDF dimension to drop: mean, sum, first, a position "
        "or a label. The other dimensions are columns.",
    )
    columns: list[Name] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_TABLE_COLUMNS,
        description="The columns to show, in this order; all of them if unset.",
    )
    filters: Filters = Field(
        default_factory=dict, description="Keep the rows whose column equals a value."
    )


class FileTable(BaseModel):
    """The rows of one input file."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["table"]
    query: FileRowsQuery
    files: list[ProjectPath] = Field(min_length=1, max_length=1)


TableDefinition = Annotated[StatisticsTable | FileTable, Field(discriminator="source")]


class TableColumn(BaseModel):
    """One column of a table."""

    name: str
    numeric: bool


class TableRenderBody(BaseModel):
    """A table to draw, the definition plus the project whose paths it names."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    definition: TableDefinition


class TableRenderResponse(BaseModel):
    """A rendered table, cut at `MAX_TABLE_ROWS` rows."""

    title: str
    columns: list[TableColumn]
    rows: list[list[str | float | bool | None]]
    total_rows: int = Field(description="The row count before the cut.")
    unit: str | None = None
    notes: list[str] = Field(default_factory=list)
    networks: list[ChartNetwork]
