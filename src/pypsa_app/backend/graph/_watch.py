"""The watch job's brief and report, and the handles every main node carries."""

from typing import Literal

from contextgraph import Fields, Handle


class WatchBrief(Fields):
    """Which run monitor a watch branch stands for."""

    monitor_id: str


class WatchReport(Fields):
    """How a watched monitor woke: `fired`, `expired` or `early`."""

    monitor_id: str
    wake: Literal["fired", "expired", "early"]
    note: str


class Watching(Fields):
    """The open watch branches a main node holds, passed on by every handover."""

    watches: tuple[Handle[WatchReport], ...] = ()


def watch_run(job) -> None:  # noqa: ANN001 the runner's JobCall, which graph files do not import
    """Report the last wake event, and return without reporting when none came."""
    if not job.events:
        return
    wake = job.events[-1]
    job.report(
        {
            "monitor_id": job.received.fields["monitor_id"],
            "wake": wake["wake"],
            "note": wake["note"],
        }
    )
