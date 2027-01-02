"""Bounds on the size of a read, checked before the read allocates."""

from recordstats.errors import StatisticsQueryError

MAX_STEP_CELLS = 20_000_000
MAX_PATTERN_LENGTH = 256
# Carriers can run into the hundreds, while other options name a handful.
MAX_FILTER_VALUES = 500
# Callers name every bus carrier of a network, which can be one per zone.
MAX_BUS_CARRIERS = 10_000
MAX_OPTION_VALUES = 100
# One kept table of an opened record, estimated before it is built.
MAX_TABLE_BYTES = 128 * 1024 * 1024
# What the DuckDB connection reading one record may use.
READ_MEMORY = "3GB"
READ_THREADS = 8


def require_within_cell_budget(members: int, steps: int) -> None:
    """Raise when a `members` x `steps` grid is over `MAX_STEP_CELLS`."""
    cells = members * steps
    if cells > MAX_STEP_CELLS:
        msg = (
            f"{members:,} × {steps:,} = {cells:,} cells exceed the limit of "  # noqa: RUF001
            f"{MAX_STEP_CELLS:,}; choose a coarser step"
        )
        raise StatisticsQueryError(msg)
