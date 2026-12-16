"""A study run's verify evidence: from its own proposal, or from its workdir."""

from __future__ import annotations

import hashlib
import tracemalloc
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.models import AgentSession, RunStatus, StudyRun
from pypsa_app.backend.schemas.store import (
    SnapshotEntry,
    SnapshotFile,
    SnapshotPublish,
    SnapshotPublished,
)
from pypsa_app.backend.services.store.snapshots import commit_proposal, current_files
from pypsa_app.backend.services.store.tier import DiskTier
from pypsa_app.backend.services.store.verify_evidence import (
    proposal_evidence,
    workdir_evidence,
)
from pypsa_app.backend.workdir.paths import project_dir
from runner.contentstore import DirectoryStore
from tests.support.study import (
    local_git_repo,
    registered_project,
    study_for,
    study_run,
)
from tests.support.users import add_user

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run, Study


SOLVED = "results/networks/solved.nc"
COLLECTED = "results/summary.csv"
VERIFY = [
    {"stage": "solved", "path": SOLVED},
    {"stage": "collected", "path": COLLECTED},
]


def _study(db: Session, tmp_path: Path) -> tuple[Project, Study]:
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return project, study_for(db, session)


def test_proposal_evidence_holds_only_the_proposals_own_files() -> None:
    files = [
        SnapshotFile(path=SOLVED, hash="a" * 64, size=1),
        SnapshotFile(path="other.nc", hash="b" * 64, size=1),
    ]

    assert proposal_evidence(VERIFY, files) == [
        {"stage": "solved", "path": SOLVED, "present": True, "hash": "a" * 64},
        {"stage": "collected", "path": COLLECTED, "present": False, "hash": None},
    ]


@pytest.mark.parametrize(
    ("entries", "present"),
    [
        ([SnapshotEntry(path=SOLVED, kind="link", target="actual.nc")], True),
        (
            [
                SnapshotEntry(path=SOLVED, kind="link", target="hop.nc"),
                SnapshotEntry(
                    path="results/networks/hop.nc", kind="link", target="actual.nc"
                ),
            ],
            True,
        ),
        ([SnapshotEntry(path="results", kind="link", target="out")], False),
        ([SnapshotEntry(path=SOLVED, kind="link", target="gone.nc")], False),
        (
            [
                SnapshotEntry(path=SOLVED, kind="link", target="loop.nc"),
                SnapshotEntry(
                    path="results/networks/loop.nc", kind="link", target="solved.nc"
                ),
            ],
            False,
        ),
    ],
)
def test_proposal_evidence_follows_the_proposals_own_links(
    *, entries: list[SnapshotEntry], present: bool
) -> None:
    files = [SnapshotFile(path="results/networks/actual.nc", hash="a" * 64, size=1)]

    [entry] = proposal_evidence([{"stage": "solved", "path": SOLVED}], files, entries)

    assert (entry["path"], entry["present"]) == (SOLVED, present)
    assert entry["hash"] == ("a" * 64 if present else None)


def test_proposal_evidence_follows_a_link_above_the_path() -> None:
    files = [SnapshotFile(path="out/networks/solved.nc", hash="a" * 64, size=1)]
    entries = [SnapshotEntry(path="results", kind="link", target="out")]

    [entry] = proposal_evidence([{"stage": "solved", "path": SOLVED}], files, entries)

    assert entry["present"] is True


@pytest.mark.parametrize(
    ("declared", "present"),
    [
        (f"./{SOLVED}", True),
        ("results//networks/solved.nc", True),
        ("results/x/../networks/solved.nc", False),
        (f"/{SOLVED}", False),
        (f"../{SOLVED}", False),
        ("", False),
    ],
)
def test_proposal_evidence_normalises_the_declared_path(
    *, declared: str, present: bool
) -> None:
    files = [SnapshotFile(path=SOLVED, hash="a" * 64, size=1)]

    [entry] = proposal_evidence([{"stage": "solved", "path": declared}], files)

    assert (entry["path"], entry["present"]) == (declared, present)


def test_proposal_evidence_refuses_a_parent_segment_even_through_a_link() -> None:
    files = [SnapshotFile(path=SOLVED, hash="a" * 64, size=1)]
    entries = [SnapshotEntry(path="results/x", kind="link", target="../out/sub")]
    declared = "results/x/../networks/solved.nc"

    [entry] = proposal_evidence([{"stage": "solved", "path": declared}], files, entries)

    assert entry["present"] is False


def test_store_and_workdir_evidence_agree_on_a_parent_segment(
    db: Session, tmp_path: Path
) -> None:
    declared = [{"stage": "solved", "path": "results/x/../networks/solved.nc"}]
    project, _study_row = _study(db, tmp_path)
    network = project_dir(project) / SOLVED
    network.parent.mkdir(parents=True)
    network.write_bytes(b"n")
    (project_dir(project) / "results" / "x").mkdir()
    files = [SnapshotFile(path=SOLVED, hash="a" * 64, size=1)]

    [store] = proposal_evidence(declared, files)
    [workdir] = workdir_evidence(project, declared)

    assert store["present"] == workdir["present"]


def test_proposal_evidence_follows_a_chain_of_forty_links() -> None:
    entries = [
        SnapshotEntry(path=f"s{i}", kind="link", target=f"s{i + 1}") for i in range(39)
    ]
    entries.append(SnapshotEntry(path="s39", kind="link", target="actual.nc"))
    files = [SnapshotFile(path="actual.nc", hash="a" * 64, size=1)]

    [entry] = proposal_evidence([{"stage": "solved", "path": "s0"}], files, entries)

    assert entry["present"] is True


def test_proposal_evidence_refuses_a_chain_of_forty_one_links() -> None:
    entries = [
        SnapshotEntry(path=f"s{i}", kind="link", target=f"s{i + 1}") for i in range(40)
    ]
    entries.append(SnapshotEntry(path="s40", kind="link", target="actual.nc"))
    files = [SnapshotFile(path="actual.nc", hash="a" * 64, size=1)]

    [entry] = proposal_evidence([{"stage": "solved", "path": "s0"}], files, entries)

    assert entry["present"] is False


def test_proposal_evidence_stays_small_on_a_deep_link_target() -> None:
    entries = [SnapshotEntry(path="a", kind="link", target="a/" * 511 + "a")]

    tracemalloc.start()
    try:
        proposal_evidence([{"stage": "solved", "path": "a/x"}], [], entries)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 50_000_000, peak


def test_workdir_evidence_marks_a_file_present_without_reading_it(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _study_row = _study(db, tmp_path)
    network = project_dir(project) / SOLVED
    network.parent.mkdir(parents=True)
    network.write_bytes(b"network")

    def no_read(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("evidence must not read the network")

    monkeypatch.setattr("pathlib.Path.open", no_read)
    monkeypatch.setattr("pathlib.Path.read_bytes", no_read)

    assert workdir_evidence(project, VERIFY) == [
        {"stage": "solved", "path": SOLVED, "present": True, "hash": None},
        {"stage": "collected", "path": COLLECTED, "present": False, "hash": None},
    ]


@pytest.mark.parametrize("path", ["results/networks", "../outside.nc", "/etc/passwd"])
def test_workdir_evidence_counts_a_directory_or_refused_path_as_missing(
    db: Session, tmp_path: Path, path: str
) -> None:
    project, _study_row = _study(db, tmp_path)
    (project_dir(project) / "results" / "networks").mkdir(parents=True)

    [entry] = workdir_evidence(project, [{"stage": "solved", "path": path}])

    assert (entry["present"], entry["hash"]) == (False, None)


def _put(store: DirectoryStore, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = store.local_path(digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest


def _propose(
    db: Session,
    tmp_path: Path,
    run: Run,
    files: dict[str, bytes],
    *,
    caller: bool = True,
    cause: str = "run",
) -> None:
    store = DirectoryStore(tmp_path / "tier")
    body = SnapshotPublish(
        base_version=0,
        refs_digest="a" * 64,
        run_id=run.id,
        cause=cause,
        files=[
            SnapshotFile(path=path, hash=_put(store, data), size=len(data))
            for path, data in files.items()
        ],
    )
    commit_proposal(
        db,
        DiskTier(store),
        run.project_id,
        body,
        caller_run_id=run.id if caller else None,
        acknowledge=caller,
    )
    db.commit()


def _evidence(db: Session, run: Run) -> list[dict[str, object]] | None:
    db.expire_all()
    return db.get(StudyRun, run.id).verify_evidence


def test_a_run_tokens_proposal_records_its_evidence(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(
        db,
        study=study,
        status=RunStatus.RUNNING,
        verify=[("solved", SOLVED), ("collected", COLLECTED)],
    )

    _propose(db, tmp_path, run, {SOLVED: b"network"})

    assert _evidence(db, run) == [
        {
            "stage": "solved",
            "path": SOLVED,
            "present": True,
            "hash": hashlib.sha256(b"network").hexdigest(),
        },
        {"stage": "collected", "path": COLLECTED, "present": False, "hash": None},
    ]


@pytest.mark.parametrize("replayed", [{SOLVED: b"network"}, {SOLVED: b"other"}])
def test_a_replay_leaves_missing_evidence_missing(
    db: Session, tmp_path: Path, replayed: dict[str, bytes]
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    _propose(db, tmp_path, run, {"other.nc": b"else"})
    row = db.get(StudyRun, run.id)
    row.verify_evidence = None
    db.commit()

    _propose(db, tmp_path, run, replayed)

    assert _evidence(db, run) is None


def test_a_replay_with_another_file_list_keeps_the_acknowledged_evidence(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    _propose(db, tmp_path, run, {SOLVED: b"network"})

    _propose(db, tmp_path, run, {"other.nc": b"else"})

    assert [e["present"] for e in _evidence(db, run)] == [True]


def test_a_hub_publish_of_the_workdir_records_no_evidence(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study, verify=[("solved", SOLVED)])

    _propose(db, tmp_path, run, {SOLVED: b"shared tree"}, caller=False)

    assert _evidence(db, run) is None


def test_a_refused_proposal_records_no_evidence(db: Session, tmp_path: Path) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )

    with pytest.raises(ForbiddenError):
        _propose(db, tmp_path, run, {SOLVED: b"network"}, cause="upload")
    db.rollback()

    assert _evidence(db, run) is None


def test_a_row_under_a_held_path_does_not_count_as_present(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    store = DirectoryStore(tmp_path / "tier")
    body = SnapshotPublish(
        base_version=0,
        refs_digest="a" * 64,
        run_id=run.id,
        cause="run",
        held=["results/networks"],
        files=[
            SnapshotFile(path=SOLVED, hash=_put(store, b"network"), size=7),
            SnapshotFile(path="keep.txt", hash=_put(store, b"k"), size=1),
        ],
    )
    commit_proposal(
        db,
        DiskTier(store),
        run.project_id,
        body,
        caller_run_id=run.id,
        acknowledge=True,
    )
    db.commit()

    assert SOLVED not in current_files(db, project.id)
    assert [e["present"] for e in _evidence(db, run)] == [False]


def test_a_declared_link_to_a_delivered_network_counts_as_present(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    store = DirectoryStore(tmp_path / "tier")
    body = SnapshotPublish(
        base_version=0,
        refs_digest="a" * 64,
        run_id=run.id,
        cause="run",
        files=[
            SnapshotFile(
                path="results/networks/actual.nc",
                hash=_put(store, b"network"),
                size=len(b"network"),
            )
        ],
        entries=[SnapshotEntry(path=SOLVED, kind="link", target="actual.nc")],
    )
    commit_proposal(
        db,
        DiskTier(store),
        run.project_id,
        body,
        caller_run_id=run.id,
        acknowledge=True,
    )
    db.commit()

    assert [e["present"] for e in _evidence(db, run)] == [True]


def test_a_no_change_retry_keeps_the_first_evidence(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    store = DirectoryStore(tmp_path / "tier")
    files = [SnapshotFile(path=SOLVED, hash=_put(store, b"network"), size=7)]

    def propose(run_id: uuid.UUID | None, cause: str, held: list[str]) -> bool:
        body = SnapshotPublish(
            base_version=0,
            refs_digest="a" * 64,
            run_id=run_id,
            cause=cause,
            files=files,
            held=held,
        )
        published = commit_proposal(
            db,
            DiskTier(store),
            run.project_id,
            body,
            caller_run_id=run_id,
            acknowledge=run_id is not None,
        )
        db.commit()
        return published.written

    propose(None, "write", [])
    assert propose(run.id, "run", []) is False
    assert [e["present"] for e in _evidence(db, run)] == [True]

    propose(run.id, "run", [SOLVED])

    assert [e["present"] for e in _evidence(db, run)] == [True]


def test_a_live_run_snapshot_after_a_no_change_ack_replaces_the_evidence(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    store = DirectoryStore(tmp_path / "tier")
    network = SnapshotFile(path=SOLVED, hash=_put(store, b"network"), size=7)
    other = SnapshotFile(path="other.nc", hash=_put(store, b"else"), size=4)

    def propose(run_id: uuid.UUID | None, cause: str, base: int, files: list) -> bool:
        body = SnapshotPublish(
            base_version=base,
            refs_digest="a" * 64,
            run_id=run_id,
            cause=cause,
            files=files,
        )
        published = commit_proposal(
            db,
            DiskTier(store),
            run.project_id,
            body,
            caller_run_id=run_id,
            acknowledge=run_id is not None,
        )
        db.commit()
        return published.written

    assert propose(None, "write", 0, [network]) is True
    assert propose(run.id, "run", 1, [network]) is False
    assert [e["present"] for e in _evidence(db, run)] == [True]

    assert propose(run.id, "run", 1, [other]) is True

    assert SOLVED not in current_files(db, project.id)
    assert [e["present"] for e in _evidence(db, run)] == [False]


@pytest.mark.parametrize(
    "hidden", [".out/networks/solved.nc", "results/.tmp/solved.nc"]
)
def test_store_and_workdir_agree_on_a_hidden_declared_path(
    db: Session, tmp_path: Path, hidden: str
) -> None:
    declared = [{"stage": "solved", "path": hidden}]
    project, _study_row = _study(db, tmp_path)
    network = project_dir(project) / hidden
    network.parent.mkdir(parents=True)
    network.write_bytes(b"n")
    files = [SnapshotFile(path=hidden, hash="a" * 64, size=1)]

    [store] = proposal_evidence(declared, files)
    [workdir] = workdir_evidence(project, declared)

    assert store["present"] is workdir["present"] is False


def test_store_and_workdir_agree_on_a_link_into_a_hidden_directory(
    db: Session, tmp_path: Path
) -> None:
    target = ".out/solved.nc"
    declared = [{"stage": "solved", "path": SOLVED}]
    project, _study_row = _study(db, tmp_path)
    root = project_dir(project)
    (root / target).parent.mkdir(parents=True)
    (root / target).write_bytes(b"n")
    (root / SOLVED).parent.mkdir(parents=True)
    (root / SOLVED).symlink_to("../../.out/solved.nc")
    files = [SnapshotFile(path=target, hash="a" * 64, size=1)]
    entries = [SnapshotEntry(path=SOLVED, kind="link", target="../../.out/solved.nc")]

    [store] = proposal_evidence(declared, files, entries)
    [workdir] = workdir_evidence(project, declared)

    assert store["present"] is workdir["present"] is False


def test_a_new_no_change_ack_against_a_newer_version_rebinds_the_evidence(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path)
    run = study_run(
        db, study=study, status=RunStatus.RUNNING, verify=[("solved", SOLVED)]
    )
    store = DirectoryStore(tmp_path / "tier")
    network = SnapshotFile(path=SOLVED, hash=_put(store, b"network"), size=7)
    other = SnapshotFile(path="other.nc", hash=_put(store, b"else"), size=4)

    def propose(
        run_id: uuid.UUID | None, cause: str, base: int, files: list[SnapshotFile]
    ) -> SnapshotPublished:
        body = SnapshotPublish(
            base_version=base,
            refs_digest="a" * 64,
            run_id=run_id,
            cause=cause,
            files=files,
        )
        published = commit_proposal(
            db,
            DiskTier(store),
            run.project_id,
            body,
            caller_run_id=run_id,
            acknowledge=run_id is not None,
        )
        db.commit()
        return published

    assert propose(None, "write", 0, [network]).written is True
    assert propose(run.id, "run", 1, [network]).written is False
    assert [e["present"] for e in _evidence(db, run)] == [True]

    assert propose(None, "write", 1, [other]).written is True
    ack = propose(run.id, "run", 2, [other])
    assert ack.written is False
    assert ack.version == 2

    assert SOLVED not in current_files(db, project.id)
    assert [e["present"] for e in _evidence(db, run)] == [False]
