"""A study run's verify evidence: from its own proposal, or from its workdir."""

from __future__ import annotations

import hashlib
import time
import tracemalloc
from typing import TYPE_CHECKING, Any, Literal

import pytest

from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.models import AgentSession, RunStatus, StudyRun
from pypsa_app.backend.schemas.store import (
    SnapshotEntry,
    SnapshotFile,
    SnapshotPublish,
    SnapshotPublished,
)
from pypsa_app.backend.services.store.snapshots import commit_proposal
from pypsa_app.backend.services.store.verify_evidence import (
    proposal_evidence,
    workdir_evidence,
)
from pypsa_app.backend.workdir.paths import project_dir
from runner.contentstore import DirectoryStore
from tests.support.hubstore import current_files
from tests.support.study import (
    local_git_repo,
    registered_project,
    study_for,
    study_run,
)
from tests.support.users import add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Study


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
        ([SnapshotEntry(path=SOLVED, kind="link", target="../../.out/s.nc")], False),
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
    files = [
        SnapshotFile(path="results/networks/actual.nc", hash="a" * 64, size=1),
        SnapshotFile(path=".out/s.nc", hash="b" * 64, size=1),
    ]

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
        (".out/networks/solved.nc", False),
        ("results/.tmp/solved.nc", False),
    ],
)
def test_proposal_evidence_normalises_the_declared_path(
    *, declared: str, present: bool
) -> None:
    files = [
        SnapshotFile(path=path, hash="a" * 64, size=1)
        for path in (SOLVED, ".out/networks/solved.nc", "results/.tmp/solved.nc")
    ]

    [entry] = proposal_evidence([{"stage": "solved", "path": declared}], files)

    assert (entry["path"], entry["present"]) == (declared, present)


def test_proposal_evidence_refuses_a_parent_segment_even_through_a_link() -> None:
    files = [SnapshotFile(path=SOLVED, hash="a" * 64, size=1)]
    entries = [SnapshotEntry(path="results/x", kind="link", target="../out/sub")]
    declared = "results/x/../networks/solved.nc"

    [entry] = proposal_evidence([{"stage": "solved", "path": declared}], files, entries)

    assert entry["present"] is False


@pytest.mark.parametrize(
    ("links", "present"),
    [(40, True), (41, False)],
    ids=["forty-links-resolve", "forty-one-links-are-refused"],
)
def test_proposal_evidence_follows_a_bounded_chain_of_links(
    *, links: int, present: bool
) -> None:
    entries = [
        SnapshotEntry(path=f"s{i}", kind="link", target=f"s{i + 1}")
        for i in range(links - 1)
    ]
    entries.append(SnapshotEntry(path=f"s{links - 1}", kind="link", target="actual.nc"))
    files = [SnapshotFile(path="actual.nc", hash="a" * 64, size=1)]

    [entry] = proposal_evidence([{"stage": "solved", "path": "s0"}], files, entries)

    assert entry["present"] is present


def test_proposal_evidence_stays_small_on_a_deep_link_target() -> None:
    entries = [SnapshotEntry(path="a", kind="link", target="a/" * 511 + "a")]

    tracemalloc.start()
    try:
        proposal_evidence([{"stage": "solved", "path": "a/x"}], [], entries)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 50_000_000, peak


@pytest.mark.parametrize(
    "rest",
    [
        pytest.param("/x" * 500, id="targets-past-the-limit"),
        pytest.param("/x" * 6, id="paths-that-stay-just-under-it"),
    ],
)
def test_proposal_evidence_follows_a_long_chain_of_long_targets_fast(
    rest: str,
) -> None:
    entries = [
        SnapshotEntry(path=f"a{i}", kind="link", target=f"a{i + 1}{rest}")
        for i in range(39)
    ]
    verify = [{"stage": "solved", "path": f"a0/f{i}"} for i in range(10_000)]

    start = time.perf_counter()
    evidence = proposal_evidence(verify, [], entries)
    elapsed = time.perf_counter() - start

    assert not any(e["present"] for e in evidence)
    assert elapsed < 5, f"{elapsed:.1f} s"


def test_proposal_evidence_takes_a_path_over_the_limit_as_absent() -> None:
    path = "a" * 513
    # Only `model_construct` can name a row past the limit.
    files = [SnapshotFile.model_construct(path=path, hash="a" * 64, size=1)]

    [entry] = proposal_evidence([{"stage": "solved", "path": path}], files)

    assert entry["present"] is False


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


def test_workdir_evidence_counts_only_plain_visible_files(
    db: Session, tmp_path: Path
) -> None:
    project, _study_row = _study(db, tmp_path)
    root = project_dir(project)
    hidden = [".out/networks/solved.nc", "results/.tmp/solved.nc"]
    for path in (SOLVED, *hidden):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(b"n")
    (root / "results/x").mkdir()
    (root / "results/hidden.nc").symlink_to("../.out/networks/solved.nc")
    refused = [
        "results/networks",
        "../outside.nc",
        "/etc/passwd",
        "results/x/../networks/solved.nc",
        "results/hidden.nc",
        *hidden,
    ]

    entries = workdir_evidence(project, [{"path": p} for p in [SOLVED, *refused]])

    assert {e["path"]: (e["present"], e["hash"]) for e in entries} == {
        SOLVED: (True, None),
        **dict.fromkeys(refused, (False, None)),
    }


def _put(store: DirectoryStore, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = store.local_path(digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest


class _Tier:
    """The blob tier of a commit over a directory, in place of the bucket."""

    def __init__(self, store: DirectoryStore) -> None:
        self.head_blob = store.size

    def put_bytes(self, key: str, data: bytes) -> None:
        del key, data  # nothing here reads the index back


class Proposals:
    """A running study run that declares `solved`, and proposals to its project."""

    def __init__(self, db: Session, tmp_path: Path) -> None:
        self.db, self.store = db, DirectoryStore(tmp_path / "tier")
        self.project, study = _study(db, tmp_path)
        self.run = study_run(
            db,
            study=study,
            status=RunStatus.RUNNING,
            verify=[("solved", SOLVED), ("linked", "l.nc"), ("collected", COLLECTED)],
        )

    def propose(
        self,
        files: dict[str, bytes],
        *,
        by: Literal["run", "hub", "session"] = "run",
        cause: str = "run",
        **body: Any,
    ) -> SnapshotPublished:
        """Commit a proposal by the run's token, by the hub for it, or by a session."""
        published = commit_proposal(
            self.db,
            _Tier(self.store),
            self.run.project_id,
            SnapshotPublish(
                **{"base_version": 0, "refs_digest": "a" * 64, **body},
                run_id=None if by == "session" else self.run.id,
                cause=cause,
                files=[
                    SnapshotFile(path=path, hash=_put(self.store, data), size=len(data))
                    for path, data in files.items()
                ],
            ),
            caller_run_id=self.run.id if by == "run" else None,
            acknowledge=by == "run",
        )
        self.db.commit()
        return published

    @property
    def evidence(self) -> list[dict[str, object]] | None:
        self.db.expire_all()
        return self.db.get(StudyRun, self.run.id).verify_evidence

    @property
    def solved(self) -> bool:
        """Whether the evidence counts the solved network as present."""
        return self.evidence[0]["present"]


@pytest.fixture
def world(db: Session, tmp_path: Path) -> Proposals:
    return Proposals(db, tmp_path)


NETWORK = {SOLVED: b"network"}
OTHER = {"other.nc": b"else"}


def test_a_run_tokens_proposal_records_its_evidence(world: Proposals) -> None:
    link = SnapshotEntry(path="l.nc", kind="link", target=SOLVED)

    world.propose(NETWORK, entries=[link])

    found = {"present": True, "hash": hashlib.sha256(b"network").hexdigest()}
    assert world.evidence == [
        {"stage": "solved", "path": SOLVED, **found},
        {"stage": "linked", "path": "l.nc", **found},
        {"stage": "collected", "path": COLLECTED, "present": False, "hash": None},
    ]


def test_a_replay_records_no_evidence(db: Session, world: Proposals) -> None:
    world.propose(NETWORK)

    world.propose(OTHER)

    assert world.solved is True
    db.get(StudyRun, world.run.id).verify_evidence = None
    db.commit()

    world.propose(NETWORK)

    assert world.evidence is None


def test_a_hub_publish_of_the_workdir_records_no_evidence(world: Proposals) -> None:
    world.propose({SOLVED: b"shared tree"}, by="hub")

    assert world.evidence is None


def test_a_refused_proposal_records_no_evidence(db: Session, world: Proposals) -> None:
    with pytest.raises(ForbiddenError):
        world.propose(NETWORK, cause="upload")
    db.rollback()

    assert world.evidence is None


def test_a_row_under_a_held_path_does_not_count_as_present(
    db: Session, world: Proposals
) -> None:
    world.propose({**NETWORK, "keep.txt": b"k"}, held=["results/networks"])

    assert set(current_files(db, world.project.id)) == {"keep.txt"}
    assert world.solved is False


def test_a_no_change_retry_keeps_the_first_evidence(world: Proposals) -> None:
    world.propose(NETWORK, by="session", cause="write")
    assert world.propose(NETWORK).written is False
    assert world.solved is True

    world.propose(NETWORK, held=[SOLVED])

    assert world.solved is True


def test_a_live_run_snapshot_after_a_no_change_ack_replaces_the_evidence(
    db: Session, world: Proposals
) -> None:
    assert world.propose(NETWORK, by="session", cause="write").written is True
    assert world.propose(NETWORK, base_version=1).written is False
    assert world.solved is True

    assert world.propose(OTHER, base_version=1).written is True

    assert SOLVED not in current_files(db, world.project.id)
    assert world.solved is False


def test_a_new_no_change_ack_against_a_newer_version_rebinds_the_evidence(
    db: Session, world: Proposals
) -> None:
    assert world.propose(NETWORK, by="session", cause="write").written is True
    assert world.propose(NETWORK, base_version=1).written is False
    assert world.solved is True

    write = world.propose(OTHER, by="session", cause="write", base_version=1)
    assert write.written is True
    ack = world.propose(OTHER, base_version=2)
    assert (ack.written, ack.version) == (False, 2)

    assert SOLVED not in current_files(db, world.project.id)
    assert world.solved is False
