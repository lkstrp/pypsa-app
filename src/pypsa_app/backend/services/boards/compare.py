"""The members of a run's comparison: which records, how named and in what order."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Run, RunStatus, Study
from pypsa_app.backend.schemas.charts import MAX_MEMBERS
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.recipes.types import ComparedMember, RunSubject
from pypsa_app.backend.services.networks.records import open_networks, optional_network
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.workdir.networks import network_record_dir, scan_networks
from pypsa_app.backend.workflows.profile import profile_for_project, result_pattern

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


class _Candidate:
    def __init__(self, path: str, source: str | None) -> None:
        self.path = path
        self.source = source
        self.stem = PurePosixPath(source or path).stem
        self.scenario: str | None = None
        self.horizon: str | None = None


def _candidates(project: Project, run: Run) -> list[_Candidate]:
    run_id = str(run.id)
    return [
        _Candidate(rec.path, rec.stamp.source_path)
        for rec in scan_networks(project).records
        if rec.stamp is not None
        and rec.stamp.run_id == run_id
        and optional_network(project, rec.path) is not None
    ]


def unconverted_networks(db: Session, project: Project, run: Run) -> list[str]:
    """Return the run's networks whose records, once converted, tell which are solved.

    Empty while the run is live, or when its results are known by path, as those are
    converted ahead.
    """
    if run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
        return []
    entries = [e for e in scan(db, project, live=True).entries if e.run_id == run.id]
    profile = profile_for_project(project)
    pattern = result_pattern(profile) if profile is not None else None
    if pattern is not None and any(
        e.source_path and pattern.fullmatch(e.source_path) for e in entries
    ):
        return []
    return [e.path for e in entries if e.state in ("available", "converting")]


def open_run_networks(db: Session, project: Project, run: Run) -> None:
    """Ask for the run's `unconverted_networks`.

    Raises `NetworkConvertingError` until they are converted.
    """
    waiting = unconverted_networks(db, project, run)
    if waiting:
        open_networks(db, project, waiting)


def _matched(run: Run, candidates: list[_Candidate]) -> list[_Candidate]:
    profile = profile_for_project(run.project)
    pattern = result_pattern(profile) if profile is not None else None
    if pattern is None:
        return []
    matched = []
    for cand in candidates:
        found = pattern.fullmatch(cand.source) if cand.source else None
        if not found:
            continue
        segments = [s for s in found.groupdict().get("run_dir", "").split("/") if s]
        cand.scenario = segments[-1] if segments else None
        cand.horizon = found.groupdict().get("planning_horizons")
        matched.append(cand)
    return matched


def _horizon_key(horizon: str | None) -> tuple[int, int, str]:
    if horizon is None:
        return (0, 0, "")
    if horizon.isdigit():
        return (1, int(horizon), "")
    return (2, 0, horizon)


def _study_order(db: Session, run: Run) -> list[str] | None:
    if run.study_id is None:
        return None
    study = db.get(Study, run.study_id)
    if study is None:
        return None
    value = (study.specs or {}).get("scenarios", {}).get("value")
    return None if value is None else [case["name"] for case in value]


def _order(db: Session, run: Run, matched: list[_Candidate]) -> list[_Candidate]:
    listed = _study_order(db, run)
    scenarios = {c.scenario for c in matched if c.scenario is not None}
    rank: dict[str | None, int] = {}
    if listed is not None and scenarios <= set(listed):
        rank = {name: i for i, name in enumerate(listed)}
    else:
        rank = {name: i for i, name in enumerate(sorted(scenarios))}
    return sorted(
        matched,
        key=lambda c: (
            rank.get(c.scenario, -1),
            _horizon_key(c.horizon),
            c.stem,
        ),
    )


def _label(cand: _Candidate, *, scenarios: bool, horizons: bool) -> str:
    if scenarios and horizons:
        return f"{cand.scenario} {cand.horizon}"
    if scenarios and cand.scenario:
        return cand.scenario
    if horizons and cand.horizon:
        return cand.horizon
    return cand.stem


def run_members(db: Session, project: Project, run: Run) -> RunSubject:
    """Return the records a run's comparison draws, named and ordered.

    With more than `MAX_MEMBERS` records to count, none is opened and the subject is
    `over_limit`.
    """
    candidates = _candidates(project, run)
    matched = _matched(run, candidates)
    # Without a match, knowing which records are solved means opening each one.
    counted = matched or candidates
    if len(counted) > MAX_MEMBERS:
        return RunSubject((), over_limit=True)
    profiles = {
        c.path: record_profile(network_record_dir(project, c.path)) for c in counted
    }
    if matched:
        ordered = _order(db, run, matched)
    else:
        ordered = sorted(
            (
                c
                for c in candidates
                if profiles[c.path].solved and not profiles[c.path].stochastic
            ),
            key=lambda c: c.stem,
        )
    scenarios = len({c.scenario for c in ordered}) > 1
    horizons = len({c.horizon for c in ordered}) > 1
    return RunSubject(
        tuple(
            ComparedMember(
                id=c.path,
                label=_label(c, scenarios=scenarios, horizons=horizons),
                scenario=c.scenario,
                horizon=c.horizon,
                profile=profiles[c.path],
            )
            for c in ordered
        )
    )
