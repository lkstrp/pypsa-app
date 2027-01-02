"""Copying a project for a session fork: rows, id remapping and files."""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    BoardEntry,
    Document,
    DocumentVersion,
    EntryOrigin,
    NetworkSourceVerdict,
    ProjectRole,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.services.projects import fork
from pypsa_app.backend.services.projects.fork import IdMap
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import (
    app_dir,
    project_dir,
    read_project_identity,
    rebuild_marker,
)
from tests.support.git import add_worktree, checkout_state, git, history_ref_of
from tests.support.memory import memory_limit
from tests.support.settings import settings_override
from tests.support.users import add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture
def db(engine_db: Session) -> Session:
    return engine_db


def test_idmap_remaps_ids_inside_json() -> None:
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    id_map = IdMap()
    id_map.add(old, new)
    value = {"a": [f"see /p/{old}/x", 3, None], "b": {"c": old}}
    assert id_map.remap(value) == {"a": [f"see /p/{new}/x", 3, None], "b": {"c": new}}
    assert id_map.get(old) == new
    assert id_map.get(str(uuid.uuid4())) is None
    # Entries added after a remap are picked up.
    other_old, other_new = str(uuid.uuid4()), str(uuid.uuid4())
    id_map.add(other_old, other_new)
    assert id_map.remap(other_old) == other_new
    assert IdMap().remap({"x": "y"}) == {"x": "y"}


def test_idmap_leaves_an_unknown_id_beside_a_known_one() -> None:
    old, new, other = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    id_map = IdMap()
    id_map.add(old, new)
    assert id_map.remap(f"{other} {old}") == f"{other} {new}"


def test_idmap_replaces_an_id_directly_after_hex_characters() -> None:
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    id_map = IdMap()
    id_map.add(old, new)
    assert id_map.remap(f"deadbeef0{old}ff") == f"deadbeef0{new}ff"


def test_idmap_remaps_many_ids_over_long_hex_text_fast() -> None:
    ids = [str(uuid.uuid5(uuid.NAMESPACE_OID, str(n))) for n in range(5_000)]
    new = str(uuid.uuid5(uuid.NAMESPACE_OID, "new"))
    id_map = IdMap()
    for old in ids:
        id_map.add(old, new)
    filler = "0123456789abcdef" * 12_500
    texts = [filler + ids[-1] for _ in range(10)]

    start = time.perf_counter()
    remapped = id_map.remap(texts)
    elapsed = time.perf_counter() - start

    with memory_limit(20):
        id_map.remap(texts)

    assert remapped == [filler + new] * 10
    assert elapsed < 2


def _source(db: Session, tmp_path: Path):
    settings_override(mode="server", app={"projects_root": str(tmp_path / "p")})
    owner = add_user(db)
    source = create_project(db, owner, "src", description="d")
    source.workflow_url = "https://example.org/wf.git"
    source.workflow_ref = "main"
    source.workflow_sha = "a" * 40
    source.workflow_error = "boom"
    source.instance_visible = True
    db.commit()
    return owner, source


def test_copy_project_copies_rows_with_remapped_ids(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    other = add_user(db)
    report = Document(project_id=source.id, kind="report", name="r", slug="r")
    db.add(report)
    db.flush()
    db.add(
        DocumentVersion(
            document_id=report.id,
            number=1,
            body={"markdown": f"project {source.id}"},
        )
    )
    message_id = uuid.uuid4()
    chart = Document(project_id=source.id, kind="chart", name="c")
    db.add(chart)
    db.flush()
    db.add(
        DocumentVersion(
            document_id=chart.id,
            number=1,
            body={"definition": {"p": str(source.id)}},
        )
    )
    entry = BoardEntry(
        project_id=source.id,
        scope_kind="results",
        scope_id=str(report.id),
        position=0,
        slug="s",
        document_id=chart.id,
        flipped=True,
        origin=EntryOrigin.ADDED,
    )
    db.add_all(
        [
            entry,
            NetworkSourceVerdict(
                project_id=source.id,
                path="a.nc",
                size=1,
                mtime_ns=2,
                kind=VerdictKind.FAILED,
                origin=SourceOrigin.UPLOAD,
            ),
        ]
    )
    db.flush()
    seeded = IdMap()
    seeded.add(str(message_id), str(uuid.uuid4()))

    copy, id_map = fork.copy_project(db, source, other, id_map=seeded)

    assert id_map is seeded
    assert copy.id != source.id
    assert copy.forked_from_id == source.id
    assert copy.path is None
    assert copy.name == "src (fork)"
    assert not copy.name_is_default
    assert not copy.instance_visible
    assert (copy.description, copy.workflow_url, copy.workflow_ref) == (
        "d",
        "https://example.org/wf.git",
        "main",
    )
    assert (copy.workflow_sha, copy.workflow_error) == ("a" * 40, "boom")
    assert [(m.user_id, m.role) for m in copy.members] == [
        (other.id, ProjectRole.OWNER)
    ]
    assert id_map.get(str(source.id)) == str(copy.id)

    (new_report,) = db.scalars(
        select(Document).where(
            Document.project_id == copy.id, Document.kind == "report"
        )
    )
    assert new_report.id != report.id
    assert id_map.get(str(report.id)) == str(new_report.id)
    (report_version,) = db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == new_report.id)
    )
    assert report_version.body == {"markdown": f"project {copy.id}"}

    (new_entry,) = db.scalars(
        select(BoardEntry).where(BoardEntry.project_id == copy.id)
    )
    assert new_entry.id != entry.id
    assert id_map.get(str(entry.id)) == str(new_entry.id)
    assert new_entry.scope_id == str(new_report.id)
    assert new_entry.flipped is True
    (new_chart,) = db.scalars(
        select(Document).where(Document.project_id == copy.id, Document.kind == "chart")
    )
    assert new_entry.document_id == new_chart.id != chart.id
    assert id_map.get(str(chart.id)) == str(new_chart.id)
    (new_version,) = db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == new_chart.id)
    )
    assert new_version.body == {"definition": {"p": str(copy.id)}}
    verdicts = db.scalars(
        select(NetworkSourceVerdict).where(NetworkSourceVerdict.project_id == copy.id)
    ).all()
    assert [(v.path, v.kind, v.origin) for v in verdicts] == [
        ("a.nc", VerdictKind.FAILED, SourceOrigin.UPLOAD)
    ]
    # The source keeps its own rows.
    assert db.get(Document, report.id) is report
    assert owner.id != other.id


def test_copy_project_keeps_the_fork_name_within_the_column(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    source.name = "x" * 255

    copy, _ = fork.copy_project(db, source, owner)

    assert copy.name == "x" * 248 + " (fork)"
    assert len(copy.name) == 255


def test_copy_project_keeps_document_history_and_leaves_the_source_alone(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    other = add_user(db)
    session = AgentSession(user_id=owner.id, project_id=source.id)
    db.add(session)
    db.flush()
    message = AgentMessage(session_id=session.id, role="user")
    db.add(message)
    db.flush()
    chart = Document(project_id=source.id, kind="chart", name="c")
    db.add(chart)
    db.flush()
    stamp = datetime(2026, 1, 2, 3, 4, 5)  # noqa: DTZ001 - columns are naive UTC
    db.add_all(
        DocumentVersion(
            document_id=chart.id,
            number=number,
            body={"definition": {}, "n": number},
            author_id=owner.id,
            by_assistant=number == 2,
            message_id=message.id if number == 2 else None,
            created_at=stamp,
        )
        for number in (1, 2, 3)
    )
    db.flush()

    copy, id_map = fork.copy_project(db, source, other)

    (new_chart,) = db.scalars(
        select(Document).where(Document.project_id == copy.id, Document.kind == "chart")
    )
    assert new_chart.id != chart.id
    versions = db.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == new_chart.id)
        .order_by(DocumentVersion.number)
    ).all()
    assert [v.number for v in versions] == [1, 2, 3]
    assert [v.author_id for v in versions] == [owner.id] * 3
    assert [v.created_at for v in versions] == [stamp] * 3
    assert [v.message_id for v in versions] == [None, message.id, None]
    assert [v.by_assistant for v in versions] == [False, True, False]
    kept = db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == chart.id)
    ).all()
    assert len(kept) == 3
    assert id_map.get(chart.id) == str(new_chart.id)


def test_copy_project_takes_only_the_named_versions_of_unlisted_documents(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    charts = [
        Document(project_id=source.id, kind="chart", name=name, listed=False)
        for name in ("named", "unnamed", "stale")
    ]
    db.add_all(charts)
    db.flush()
    db.add_all(
        DocumentVersion(document_id=chart.id, number=number, body={"definition": {}})
        for chart in charts
        for number in (1, 2, 3)
    )
    db.flush()
    named, unnamed, stale = charts

    copy, id_map = fork.copy_project(
        db, source, owner, keep_unlisted={named.id: {2}, stale.id: {7}}
    )

    (new_chart,) = db.scalars(select(Document).where(Document.project_id == copy.id))
    assert (new_chart.name, new_chart.listed) == ("named", False)
    assert db.scalars(
        select(DocumentVersion.number).where(
            DocumentVersion.document_id == new_chart.id
        )
    ).all() == [2]
    assert id_map.get(unnamed.id) is id_map.get(stale.id) is None


def _git(cwd: Path, *args: str) -> str:
    return git(*args, cwd=cwd)


def test_copy_project_files_and_isolation(db: Session, tmp_path: Path) -> None:
    owner, source = _source(db, tmp_path)
    src_dir = project_dir(source)
    (src_dir / "Snakefile").write_text("rule a: pass")
    (src_dir / "results").mkdir()
    (src_dir / "results" / "out.txt").write_text("x")
    (src_dir / "link").symlink_to("Snakefile")
    _git(src_dir, "init", "-q")
    _git(src_dir, "add", "Snakefile")
    _git(src_dir, "commit", "-qm", "init")
    kept, dropped = uuid.uuid4(), uuid.uuid4()
    new_session = uuid.uuid4()
    for sid in (kept, dropped):
        (app_dir(source) / "sessions" / str(sid)).mkdir(parents=True)
        (app_dir(source) / "sessions" / str(sid) / "n.txt").write_text(str(sid))

    copy, _ = fork.copy_project(db, source, owner)
    fork.copy_project_files(source, copy, session_ids={kept: new_session})

    dest = project_dir(copy)
    assert dest != src_dir
    assert (dest / "Snakefile").read_text() == "rule a: pass"
    assert (dest / "results" / "out.txt").read_text() == "x"
    assert (dest / "link").is_symlink()
    assert _git(dest, "log", "--format=%H") == _git(src_dir, "log", "--format=%H")
    assert read_project_identity(dest) == copy.id
    assert json.loads((app_dir(copy) / "project.json").read_text()) == {
        "project_id": str(copy.id)
    }
    sessions = sorted(p.name for p in (app_dir(copy) / "sessions").iterdir())
    assert sessions == [str(new_session)]
    assert (app_dir(copy) / "sessions" / str(new_session) / "n.txt").read_text() == str(
        kept
    )

    # Isolation: writes in the copy and extra board rows stay in the copy.
    (dest / "only-in-copy.txt").write_text("y")
    db.add(
        BoardEntry(
            project_id=copy.id,
            scope_kind="results",
            scope_id="n",
            position=0,
            origin=EntryOrigin.ADDED,
        )
    )
    db.flush()
    assert not (src_dir / "only-in-copy.txt").exists()
    assert (
        db.scalar(select(BoardEntry).where(BoardEntry.project_id == source.id)) is None
    )


def _checkout_bytes(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


@pytest.mark.parametrize("registered", [True, False], ids=["registered", "app-owned"])
def test_a_fork_has_the_sources_log_on_a_branch_of_its_own(
    db: Session, tmp_path: Path, *, registered: bool
) -> None:
    owner, source = _source(db, tmp_path)
    if registered:
        source.path = str(tmp_path / "mine")
        db.commit()
    src_dir = project_dir(source)
    src_dir.mkdir(exist_ok=True)
    _git(src_dir, "init", "-q", "-b", "main")
    (src_dir / "a.txt").write_text("pin")
    _git(src_dir, "add", "a.txt")
    _git(src_dir, "commit", "-qm", "pin")
    for text in ("one", "two"):
        (src_dir / "a.txt").write_text(text)
        history.commit_paths(
            source, None, author=history.ASSISTANT, subject=text, trailers=[]
        )
    (src_dir / "a.txt").write_text("pending")
    before = _checkout_bytes(src_dir)
    log = _git(src_dir, "log", "--format=%H %s", history.tip(source))
    copy, _ = fork.copy_project(db, source, owner)

    fork.copy_project_files(source, copy, session_ids={})

    dest = project_dir(copy)
    assert _git(dest, "log", "--format=%H %s") == log
    assert _git(dest, "symbolic-ref", "HEAD") == "refs/heads/pypsa-app/src-fork"
    assert history.tip(copy) == history.tip(source)
    assert _git(dest, "for-each-ref", "refs/pypsa-app/") == ""
    branches = _git(dest, "for-each-ref", "--format=%(refname)", "refs/heads/")
    # The source's own branch of the app's is gone, the user's `main` stays.
    assert branches.splitlines() == ["refs/heads/main", "refs/heads/pypsa-app/src-fork"]
    assert _git(dest, "diff", "--cached", "--name-only") == ""
    assert _git(dest, "status", "--porcelain", "-uno") == "M a.txt"
    assert _checkout_bytes(src_dir) == before


def test_a_fork_of_a_sparse_checkout_reads_no_file_as_deleted(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    src_dir = project_dir(source)
    _git(src_dir, "init", "-q")
    for name in ("a", "b"):
        (src_dir / name).mkdir()
        (src_dir / name / "x.txt").write_text(name)
    _git(src_dir, "add", "a", "b")
    _git(src_dir, "commit", "-qm", "folders")
    _git(src_dir, "sparse-checkout", "set", "a")
    assert "b/x.txt" not in history.pending_paths(source)
    copy, _ = fork.copy_project(db, source, owner)

    fork.copy_project_files(source, copy, session_ids={})

    assert "b/x.txt" not in history.pending_paths(copy)


def test_a_half_rebuilt_project_is_not_copied(db: Session, tmp_path: Path) -> None:
    owner, source = _source(db, tmp_path)
    source.snapshot_version = 1
    copy, _ = fork.copy_project(db, source, owner)
    marker = rebuild_marker(project_dir(source))
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()

    with pytest.raises(UnavailableError, match="not restored yet"):
        fork.copy_project_files(source, copy, session_ids={})

    assert not project_dir(copy).exists()


def test_a_commit_made_during_a_copy_leaves_no_ref_without_its_object(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, source = _source(db, tmp_path)
    src_dir = project_dir(source)
    _git(src_dir, "init", "-q")
    (src_dir / "a.txt").write_text("one")
    _git(src_dir, "add", "a.txt")
    _git(src_dir, "commit", "-qm", "one")
    copy, _ = fork.copy_project(db, source, owner)
    real_copy2 = shutil.copy2
    committed: list[str] = []

    def commit_before_the_first_ref(src: str, dst: str, **kwargs: bool) -> object:
        if "/.git/refs/" in os.fspath(src) and not committed:
            (src_dir / "a.txt").write_text("two")
            _git(src_dir, "commit", "-qam", "two")
            committed.append(src)
        return real_copy2(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copy2", commit_before_the_first_ref)
    fork.copy_project_files(source, copy, session_ids={})

    assert committed
    _git(project_dir(copy), "fsck", "--full")


def test_a_fork_of_a_linked_git_dir_leaves_the_source_alone(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    owner, source = _source(db, tmp_path)
    source.path = str(tmp_path / "mine")
    db.commit()
    src_dir = project_dir(source)
    src_dir.mkdir()
    store = tmp_path / "elsewhere.git"
    _git(src_dir, "init", "-q", "-b", "main")
    (src_dir / "a.txt").write_text("pin")
    _git(src_dir, "add", "a.txt")
    _git(src_dir, "commit", "-qm", "pin")
    (src_dir / ".git").rename(store)
    (src_dir / ".git").symlink_to(store)
    # Detached maintenance would drop its lock file between the two snapshots.
    assert "maintenance run" not in trace.read_text()
    before = _checkout_bytes(store)
    # A lock a git command of the source holds while the copy runs.
    (store / "index.lock").write_text("")
    copy, _ = fork.copy_project(db, source, owner)

    fork.copy_project_files(source, copy, session_ids={})

    (store / "index.lock").unlink()
    assert _checkout_bytes(store) == before
    assert _git(src_dir, "symbolic-ref", "HEAD") == "refs/heads/main"
    dest = project_dir(copy)
    assert not (dest / ".git").is_symlink()
    assert _git(dest, "symbolic-ref", "HEAD") == "refs/heads/pypsa-app/src-fork"


@pytest.mark.parametrize("sparse", [False, True], ids=["full", "sparse"])
def test_a_fork_of_a_linked_worktree_gets_a_repository_of_its_own(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, sparse: bool
) -> None:
    config = tmp_path / "gitconfig"
    config.write_text("[clone]\n\tdefaultRemoteName = upstream\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    owner, source = _source(db, tmp_path)
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    for name in ("a", "b"):
        (main / name).mkdir()
        (main / name / "x.txt").write_text(name)
    _git(main, "add", "a", "b")
    _git(main, "commit", "-qm", "pin")
    _git(main, "remote", "add", "origin", "https://example.org/wf.git")
    (main / ".git" / "info" / "exclude").write_text("private.txt\n")
    src_dir = add_worktree(main, tmp_path / "mine")
    if sparse:
        _git(src_dir, "sparse-checkout", "set", "a")
    source.path = str(src_dir)
    db.commit()
    (src_dir / "a" / "x.txt").write_text("one")
    history.commit_paths(
        source, None, author=history.ASSISTANT, subject="one", trailers=[]
    )
    (src_dir / "a" / "x.txt").write_text("pending")
    (src_dir / "private.txt").write_text("secret")
    log = _git(src_dir, "log", "--format=%H %s", history.tip(source))
    refs = _git(main, "for-each-ref")
    index = main / ".git" / "worktrees" / "mine" / "index"
    before = (
        checkout_state(main),
        _git(src_dir, "rev-parse", "HEAD"),
        _git(src_dir, "symbolic-ref", "HEAD"),
        index.read_bytes(),
    )
    copy, _ = fork.copy_project(db, source, owner)

    fork.copy_project_files(source, copy, session_ids={})

    dest = project_dir(copy)
    assert (dest / ".git").is_dir()
    assert _git(dest, "log", "--format=%H %s") == log
    assert _git(dest, "symbolic-ref", "HEAD") == "refs/heads/pypsa-app/src-fork"
    assert _git(dest, "for-each-ref", "refs/pypsa-app/") == ""
    assert _git(dest, "remote", "get-url", "origin") == "https://example.org/wf.git"
    assert history.pending_paths(copy) == {"a/x.txt"}
    assert (dest / "a" / "x.txt").read_text() == "pending"
    assert (
        checkout_state(main),
        _git(src_dir, "rev-parse", "HEAD"),
        _git(src_dir, "symbolic-ref", "HEAD"),
        index.read_bytes(),
    ) == before
    assert _git(main, "for-each-ref") == refs
    assert _git(main, "for-each-ref", history_ref_of(source.id))


def _commit_two_versions(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for text in ("one", "two"):
        (repo / "x.txt").write_text(text)
        _git(repo, "add", "x.txt")
        _git(repo, "commit", "-qm", text)


def _fork_worktree(db: Session, tmp_path: Path, main: Path):
    """Fork a project registered on a new linked worktree of `main`."""
    owner, source = _source(db, tmp_path)
    source.path = str(add_worktree(main, tmp_path / "mine"))
    db.commit()
    copy, _ = fork.copy_project(db, source, owner)
    fork.copy_project_files(source, copy, session_ids={})
    return copy


@pytest.mark.parametrize("complete", [False, True], ids=["lacking", "complete"])
def test_a_fork_of_a_partial_clone_needs_all_its_objects(
    db: Session, tmp_path: Path, *, complete: bool
) -> None:
    origin, main = tmp_path / "origin", tmp_path / "main"
    _commit_two_versions(origin)
    _git(origin, "config", "uploadpack.allowFilter", "true")
    _git(tmp_path, "clone", "-q", "--filter=blob:none", origin.as_uri(), str(main))
    if complete:
        # Reading the old version fetches the one blob the filter left out.
        _git(main, "show", "HEAD~1:x.txt")

    if complete:
        copy = _fork_worktree(db, tmp_path, main)
        assert _git(project_dir(copy), "show", "HEAD~1:x.txt") == "one"
        return
    with pytest.raises(UnprocessableError, match="partial clone") as refused:
        _fork_worktree(db, tmp_path, main)
    assert str(tmp_path) not in refused.value.detail
    assert not list((tmp_path / "p").rglob("x.txt"))


def test_a_failed_clone_names_no_path(db: Session, tmp_path: Path) -> None:
    main = tmp_path / "main"
    _commit_two_versions(main)
    blob = _git(main, "rev-parse", "HEAD~1:x.txt")
    (main / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    with pytest.raises(UnprocessableError, match="could not be cloned") as refused:
        _fork_worktree(db, tmp_path, main)
    assert str(tmp_path) not in refused.value.detail


def test_a_fork_of_an_app_owned_project_follows_no_gitfile(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    other = tmp_path / "other"
    _commit_two_versions(other)
    src_dir = project_dir(source)
    (src_dir / ".git").write_text(f"gitdir: {other / '.git'}\n")
    copy, _ = fork.copy_project(db, source, owner)

    fork.copy_project_files(source, copy, session_ids={})

    assert not (project_dir(copy) / ".git").exists()


def test_copy_project_files_removes_partial_dest_on_failure(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, source = _source(db, tmp_path)
    (project_dir(source) / "a.txt").write_text("x")
    (project_dir(source) / "b.txt").write_text("y")
    copy, _ = fork.copy_project(db, source, owner)
    real_copy2 = shutil.copy2
    calls: list[object] = []

    def copy_once_then_fail(src: str, dst: str, **kwargs: bool) -> object:
        if calls:
            msg = "disk full"
            raise OSError(msg)
        calls.append(src)
        return real_copy2(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copy2", copy_once_then_fail)
    with pytest.raises(OSError, match="disk full"):
        fork.copy_project_files(source, copy, session_ids={})
    assert not project_dir(copy).exists()


def test_copy_project_copies_map_documents(db: Session, tmp_path: Path) -> None:
    _, source = _source(db, tmp_path)
    other = add_user(db)
    spec = {"version": 1, "camera": None, "basemap": None, "layers": []}
    doc = Document(project_id=source.id, kind="map", name="m", slug="m")
    db.add(doc)
    db.flush()
    db.add(DocumentVersion(document_id=doc.id, number=1, body=spec))
    db.flush()

    copy, id_map = fork.copy_project(db, source, other)

    (new_doc,) = db.scalars(
        select(Document).where(Document.project_id == copy.id, Document.kind == "map")
    )
    assert new_doc.id != doc.id
    assert id_map.get(str(doc.id)) == str(new_doc.id)
    (version,) = db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == new_doc.id)
    )
    assert (new_doc.name, version.body) == ("m", spec)
    assert db.get(Document, doc.id) is doc
