"""The visible workdir: resolution guards, listing and size-limited writes."""

import hashlib
import os
import shutil
import stat
import threading
import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, NotFoundError, PayloadTooLargeError
from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    app_dir,
    ensure_app_dir,
    project_dir,
    store_dir,
)
from pypsa_app.backend.workdir.tree import (
    WorkdirEntry,
    list_workdir,
    resolve_visible,
    resolve_workdir_file,
    top_level_symlinks,
    visible_stat,
    write_workdir_file,
)
from runner.plugin.pypsa_app_snapshot._guest_stat import guest_symlink_target
from runner.plugin.pypsa_app_snapshot._walk import load_state, save_state
from runner.sitetier import tier_root
from tests.support.settings import settings_override
from tests.support.workdir import (
    link_cached_output,
    pseudo_link,
    put_file,
)
from tests.support.xattr import plant_guest_stat


def put_cache_file(rel_path: str, data: bytes = b"cached bytes") -> Path:
    """A file under the content store, as if the storage plugin had moved it there."""
    path = store_dir() / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def pseudo_link_with_nul_target(project: Project, rel_path: str) -> Path:
    """A pseudo-symlink whose target text has an embedded NUL, which decodes to `None`
    though its mode is `S_ISLNK`."""
    path = project_dir(project) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"results/\x00nope.txt")
    plant_guest_stat(path, uid=os.getuid(), gid=os.getgid(), mode=stat.S_IFLNK | 0o777)
    return path


def _detached(**kwargs) -> Project:
    """A Project that was never persisted, enough for pure path math."""
    return Project(id=uuid.uuid4(), name="p", **kwargs)


def test_app_dir_stays_out_of_the_listing_and_resolution(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    put_file(project, "Snakefile")

    assert [e.path for e in list_workdir(project)] == ["Snakefile"]
    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, ".pypsa-app/project.json")


def test_resolve_returns_the_file_inside_the_workdir(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "data/input.csv")

    resolved = resolve_workdir_file(project, "data/input.csv")

    assert resolved == project_dir(project) / "data" / "input.csv"
    assert resolved.is_file()


def test_resolve_reads_inside_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env
    put_file(project, "config/config.yaml", b"scenario: base\n")

    resolved = resolve_workdir_file(project, "config/config.yaml")

    assert resolved == Path(project.path) / "config" / "config.yaml"
    assert resolved.read_bytes() == b"scenario: base\n"


def test_resolve_rejects_parent_traversal(store_env) -> None:
    _db, _user, project = store_env
    outside = project_dir(project).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "../outside.txt")


def test_resolve_rejects_parent_traversal_out_of_a_registered_dir(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    outside = Path(project.path).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "../outside.txt")


def test_resolve_rejects_absolute_paths(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "/etc/passwd")


def test_resolve_rejects_symlink_escape(store_env, tmp_path: Path) -> None:
    _db, _user, project = store_env
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    (project_dir(project) / "link.txt").symlink_to(secret)

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "link.txt")


def test_resolve_rejects_dot_prefixed_segments(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, ".git/config")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, ".git/config")


def test_resolve_follows_a_cached_output_symlink(store_env) -> None:
    """A cache hit resolves and reads the cached bytes, and lists as a file with the
    cached size."""
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved.read_bytes() == b"cached bytes"
    assert list_workdir(project, "results") == [
        WorkdirEntry("shared.txt", "results/shared.txt", "file", len(b"cached bytes"))
    ]


def test_resolve_follows_a_cached_output_symlink_in_a_registered_directory(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    cache_file = put_cache_file("objects/ab/abc123")
    link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved.read_bytes() == b"cached bytes"


def test_resolve_rejects_a_dot_prefixed_key_even_into_the_cache(store_env) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    link_cached_output(project, ".pypsa-app/x", cache_file)

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, ".pypsa-app/x")


def test_list_of_a_cache_directory_symlink_lists_its_children(store_env) -> None:
    """A `directory()` cache hit lists its children keyed on the request path and never
    raises ValueError."""
    _db, _user, project = store_env
    cache_dir = store_dir() / "objects" / "bundle-hash"
    cache_dir.mkdir(parents=True)
    (cache_dir / "part1.csv").write_bytes(b"ab")
    link_cached_output(project, "results/bundle", cache_dir)

    entries = list_workdir(project, "results/bundle")

    assert entries == [WorkdirEntry("part1.csv", "results/bundle/part1.csv", "file", 2)]


def test_resolve_returns_the_resolved_cache_target_not_the_link(store_env) -> None:
    """TOCTOU guard: the returned path is the cache target, not the live symlink, so a
    flip cannot retarget it."""
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    link = link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved == cache_file.resolve()
    assert resolved != link
    assert not resolved.is_symlink()


def test_resolve_survives_a_store_link_landing_mid_resolution(store_env) -> None:
    """A store link a concurrent fill swaps in mid-resolution is not an escape."""
    _db, _user, project = store_env
    blob = store_dir() / "objects" / "ab" / "abc123"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"new")
    leaf = put_file(project, "results/a.nc", b"new")
    plain, linked = leaf.with_name(".plain"), leaf.with_name(".linked")
    stop = threading.Event()

    def flip() -> None:
        while not stop.is_set():
            linked.symlink_to(blob)
            linked.replace(leaf)
            plain.write_bytes(b"new")
            plain.replace(leaf)

    flipper = threading.Thread(target=flip)
    flipper.start()
    try:
        resolved = {
            resolve_visible(project, "results/a.nc", must_exist=False)
            for _ in range(2000)
        }
    finally:
        stop.set()
        flipper.join()

    assert resolved <= {blob.resolve(), leaf}


def test_resolve_rejects_a_symlink_aliasing_the_hidden_tree(store_env) -> None:
    """A symlink whose target, not its key, has a dot segment must not expose the dot-
    hidden app tree."""
    _db, _user, project = store_env
    ensure_app_dir(project)

    (project_dir(project) / "alias").symlink_to(app_dir(project))

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "alias/project.json")


def test_list_rejects_a_symlink_aliasing_the_hidden_tree(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)

    (project_dir(project) / "alias").symlink_to(app_dir(project))

    with pytest.raises(NotFoundError):
        list_workdir(project, "alias")


def test_resolve_rejects_a_symlink_reading_the_workdirs_git_config(store_env) -> None:
    """A symlink aliasing `.git/config`, which can hold a credentialed clone URL, is
    refused."""
    _db, _user, project = store_env
    put_file(project, ".git/config", b"[remote]\nurl = https://user:pw@host/repo\n")
    (project_dir(project) / "leaf.json").symlink_to(
        project_dir(project) / ".git" / "config"
    )

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "leaf.json")


def test_resolve_missing_file_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "data/nope.csv")


# --- pseudo-symlinks (guest-written, xattr-carrying regular files) ---------


def test_resolve_follows_a_pseudo_symlink_into_the_cache(store_env) -> None:
    """A guest-recorded pseudo-symlink resolves exactly like the real cache-hit
    symlink."""
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved == cache_file.resolve()
    assert resolved.read_bytes() == b"cached bytes"


def test_resolve_follows_a_relative_pseudo_symlink_into_a_sibling_file(
    store_env,
) -> None:
    _db, _user, project = store_env
    put_file(project, "results/other.txt", b"sibling bytes")
    pseudo_link(project, "results/alias.txt", "other.txt")

    resolved = resolve_workdir_file(project, "results/alias.txt")

    assert resolved == project_dir(project) / "results" / "other.txt"
    assert resolved.read_bytes() == b"sibling bytes"


def test_resolve_rejects_a_pseudo_symlink_pointing_outside_both_containments(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "leaf.txt", "/etc/passwd")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "leaf.txt")


def test_resolve_rejects_a_pseudo_symlink_pointing_at_a_missing_target(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "leaf.txt", "results/nope.txt")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "leaf.txt")


def test_resolve_rejects_a_pseudo_symlink_aliasing_the_hidden_tree(
    store_env,
) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    pseudo_link(project, "sub/alias.json", "../.pypsa-app/project.json")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "sub/alias.json")


def test_list_shows_a_pseudo_symlinks_target_size(store_env) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    assert list_workdir(project, "results") == [
        WorkdirEntry("shared.txt", "results/shared.txt", "file", len(b"cached bytes"))
    ]


def test_list_shows_zero_size_for_a_pseudo_symlink_with_a_missing_target(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "results/dangling.txt", "results/nope.txt")

    assert list_workdir(project, "results") == [
        WorkdirEntry("dangling.txt", "results/dangling.txt", "file", 0)
    ]


def test_list_shows_zero_size_for_a_pseudo_symlink_outside_containment(
    store_env,
) -> None:
    """A target outside the root and cache (here `/etc/passwd`) reports size 0, so a
    listing is no metadata oracle."""
    _db, _user, project = store_env
    pseudo_link(project, "results/escape.txt", "/etc/passwd")

    assert list_workdir(project, "results") == [
        WorkdirEntry("escape.txt", "results/escape.txt", "file", 0)
    ]


def test_resolve_rejects_a_pseudo_symlink_chain(store_env) -> None:
    """A pseudo-symlink pointing at another pseudo-symlink refuses like a dangling
    link."""
    _db, _user, project = store_env
    put_file(project, "results/real.txt", b"real bytes")
    pseudo_link(project, "results/inner.txt", "real.txt")
    pseudo_link(project, "results/outer.txt", "inner.txt")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "results/outer.txt")


def test_resolve_rejects_a_pseudo_symlink_pointing_at_a_directory(store_env) -> None:
    """A directory target 404s like a dangling link."""
    _db, _user, project = store_env
    (project_dir(project) / "results" / "adir").mkdir(parents=True)
    pseudo_link(project, "results/to_dir.txt", "adir")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "results/to_dir.txt")


def test_list_shows_zero_size_for_a_pseudo_symlink_chain(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "results/real.txt", b"real bytes")
    pseudo_link(project, "results/inner.txt", "real.txt")
    pseudo_link(project, "results/outer.txt", "inner.txt")

    entries = {e.name: e for e in list_workdir(project, "results")}

    assert entries["outer.txt"] == WorkdirEntry(
        "outer.txt", "results/outer.txt", "file", 0
    )


def test_list_shows_zero_size_for_a_pseudo_symlink_pointing_at_a_directory(
    store_env,
) -> None:
    _db, _user, project = store_env
    (project_dir(project) / "results" / "adir").mkdir(parents=True)
    pseudo_link(project, "results/to_dir.txt", "adir")

    entries = {e.name: e for e in list_workdir(project, "results")}

    assert entries["to_dir.txt"] == WorkdirEntry(
        "to_dir.txt", "results/to_dir.txt", "file", 0
    )


def test_write_over_a_nul_target_pseudo_symlink_unlinks_it_first(store_env) -> None:
    """A pseudo-symlink with a NUL in its target must still be unlinked before an
    upload,
    keyed off its xattr mode."""
    _db, _user, project = store_env
    pseudo_link_with_nul_target(project, "results/nul.txt")

    entry = write_workdir_file(
        project, "results/nul.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("nul.txt", "results/nul.txt", "file", 9)
    written = project_dir(project) / "results" / "nul.txt"
    assert written.read_bytes() == b"new bytes"
    assert guest_symlink_target(written) is None


def test_write_to_a_pseudo_symlink_replaces_it_without_touching_the_cache(
    store_env,
) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    entry = write_workdir_file(
        project, "results/shared.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("shared.txt", "results/shared.txt", "file", 9)
    assert cache_file.read_bytes() == b"cached bytes"
    written = project_dir(project) / "results" / "shared.txt"
    assert not written.is_symlink()
    assert written.read_bytes() == b"new bytes"


# --- listing --------------------------------------------------------------


def test_list_root_puts_dirs_first_then_files_case_insensitive(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "config.yaml", b"cfg")
    put_file(project, "Zeta.txt", b"ab")
    put_file(project, "Results/deep/b.csv", b"abcd")
    put_file(project, "data/a.csv", b"ab")

    entries = list_workdir(project)

    assert entries == [
        WorkdirEntry("data", "data", "dir", None),
        WorkdirEntry("Results", "Results", "dir", None),
        WorkdirEntry("config.yaml", "config.yaml", "file", 3),
        WorkdirEntry("Zeta.txt", "Zeta.txt", "file", 2),
    ]


def test_list_subdirectory_returns_direct_children_with_full_paths(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "data/a.csv", b"ab")
    put_file(project, "data/deep/b.csv", b"abcd")

    entries = list_workdir(project, "data")

    assert entries == [
        WorkdirEntry("deep", "data/deep", "dir", None),
        WorkdirEntry("a.csv", "data/a.csv", "file", 2),
    ]


def test_list_skips_dot_prefixed_names(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, ".git/config")
    put_file(project, ".snakemake/log.txt")
    put_file(project, "data/.hidden")
    put_file(project, "data/kept.csv")

    assert [e.path for e in list_workdir(project)] == ["data"]
    assert [e.path for e in list_workdir(project, "data")] == ["data/kept.csv"]


def test_list_rejects_dot_segments_and_traversal(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    put_file(project, "data/kept.csv")

    with pytest.raises(ForbiddenError):
        list_workdir(project, "data/../.git")
    with pytest.raises(NotFoundError):
        list_workdir(project, ".pypsa-app")


def test_list_of_a_file_raises(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "config.yaml")

    with pytest.raises(NotFoundError):
        list_workdir(project, "config.yaml")


def test_list_of_a_missing_subdirectory_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(NotFoundError):
        list_workdir(project, "nope")


def test_list_of_a_registered_directory_hides_dotfiles(registered_env) -> None:
    _db, _user, project = registered_env
    put_file(project, "Snakefile", b"rule all:\n")
    put_file(project, ".pypsa-app/project.json", b"{}")

    assert [e.path for e in list_workdir(project)] == ["Snakefile"]


def test_list_of_a_missing_workdir_is_empty(engine_db) -> None:

    assert list_workdir(_detached()) == []


# --- writing --------------------------------------------------------------


def test_write_creates_parents_and_reports_the_entry(store_env) -> None:
    _db, _user, project = store_env

    entry = write_workdir_file(
        project, "data/sub/new.txt", [b"ab", b"cd"], max_bytes=100
    )

    assert entry == WorkdirEntry("new.txt", "data/sub/new.txt", "file", 4)
    written = project_dir(project) / "data" / "sub" / "new.txt"
    assert written.read_bytes() == b"abcd"


def test_write_breaks_a_hardlink_instead_of_rewriting_its_sibling(store_env) -> None:
    _db, _user, project = store_env
    write_workdir_file(project, "bin/a.sh", [b"same"], max_bytes=100)
    root = project_dir(project)
    (root / "bin" / "b.sh").hardlink_to(root / "bin" / "a.sh")

    write_workdir_file(project, "bin/a.sh", [b"edited"], max_bytes=100)

    assert (root / "bin" / "a.sh").read_bytes() == b"edited"
    assert (root / "bin" / "b.sh").read_bytes() == b"same"


def test_write_keeps_the_mode_of_an_executable_hardlinked_file(store_env) -> None:
    _db, _user, project = store_env
    write_workdir_file(project, "bin/a.sh", [b"same"], max_bytes=100)
    root = project_dir(project)
    (root / "bin" / "a.sh").chmod(0o755)
    (root / "bin" / "b.sh").hardlink_to(root / "bin" / "a.sh")

    write_workdir_file(project, "bin/a.sh", [b"edited"], max_bytes=100)

    assert (root / "bin" / "a.sh").read_bytes() == b"edited"
    assert (root / "bin" / "a.sh").stat().st_mode & 0o777 == 0o755
    assert (root / "bin" / "b.sh").read_bytes() == b"same"
    assert (root / "bin" / "b.sh").stat().st_mode & 0o777 == 0o755


def test_write_accepts_a_networks_key_as_repo_content(store_env) -> None:
    _db, _user, project = store_env

    entry = write_workdir_file(project, "networks/n.nc", [b"x"], max_bytes=100)

    assert entry == WorkdirEntry("n.nc", "networks/n.nc", "file", 1)


def test_write_lands_in_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env

    entry = write_workdir_file(project, "data/new.txt", [b"abcd"], max_bytes=100)

    assert entry == WorkdirEntry("new.txt", "data/new.txt", "file", 4)
    assert (Path(project.path) / "data" / "new.txt").read_bytes() == b"abcd"


def test_write_before_the_clone_refuses(engine_db) -> None:
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        with pytest.raises(WorkflowNotReadyError):
            write_workdir_file(project, "config.yaml", [b"x"], max_bytes=100)

        # Nothing was created, so a later clone still finds an empty target.
        assert not project_dir(project).exists()


def test_write_refuses_escapes(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(ForbiddenError):
        write_workdir_file(project, "../evil.txt", [b"x"], max_bytes=100)


def test_write_to_a_cache_symlink_replaces_it_without_touching_the_cache(
    store_env,
) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("objects/ab/abc123")
    link = link_cached_output(project, "results/shared.txt", cache_file)
    assert link.is_symlink()

    entry = write_workdir_file(
        project, "results/shared.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("shared.txt", "results/shared.txt", "file", 9)
    assert cache_file.read_bytes() == b"cached bytes"
    written = project_dir(project) / "results" / "shared.txt"
    assert not written.is_symlink()
    assert written.read_bytes() == b"new bytes"


def test_write_over_the_limit_raises_and_leaves_no_file(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(PayloadTooLargeError, match="too large"):
        write_workdir_file(project, "data/big.bin", [b"x" * 6], max_bytes=5)

    assert not (project_dir(project) / "data" / "big.bin").exists()


# --- top-level symlinks and the bare guard ----------------------------------


def test_top_level_symlinks_lists_a_root_link_and_not_a_nested_one(
    store_env, tmp_path: Path
) -> None:
    _db, _user, project = store_env
    root = project_dir(project)
    target = tmp_path / "shared"
    target.mkdir()
    (root / "results").symlink_to(target)
    put_file(project, "Snakefile")
    (root / "sub").mkdir()
    (root / "sub" / "inner").symlink_to(target)

    assert top_level_symlinks(project) == ["results"]


def test_visible_key_resolution_allows_a_missing_key_only_when_not_required(
    store_env,
) -> None:
    _db, _user, project = store_env

    assert resolve_visible(project, "new/file.txt", must_exist=False) == (
        project_dir(project).resolve() / "new" / "file.txt"
    )
    with pytest.raises(NotFoundError):
        resolve_visible(project, "new/file.txt", must_exist=True)
    with pytest.raises(NotFoundError):
        resolve_visible(project, ".git/config", must_exist=False)


def test_resolve_follows_a_store_link_and_refuses_one_outside_both_roots(
    store_env, tmp_path: Path
) -> None:
    """A link into the content store resolves like a cache link; any other target
    outside the project is refused."""
    _db, _user, project = store_env
    stored = store_dir() / "ab" / ("ab" + "0" * 62)
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"stored bytes")
    (project_dir(project) / "results").mkdir()
    (project_dir(project) / "results" / "kept.nc").symlink_to(stored)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (project_dir(project) / "results" / "bad.nc").symlink_to(outside)

    resolved = resolve_workdir_file(project, "results/kept.nc")

    assert resolved == stored.resolve()
    assert resolved.read_bytes() == b"stored bytes"
    with pytest.raises((ForbiddenError, NotFoundError)):
        resolve_workdir_file(project, "results/bad.nc")
    listed = {e.name: e.size for e in list_workdir(project, "results")}
    assert listed["kept.nc"] == len(b"stored bytes")


@pytest.fixture
def lazy_world(store_env, monkeypatch: pytest.MonkeyPatch):
    """A project whose large row is a dangling tier link on a bucket-backed hub."""
    from pypsa_app.backend.services.projects import publish as hub
    from tests.support.hubstore import hub_bucket

    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store={"lazy_min_bytes": 100})
        put_file(project, "results/big.nc", b"b" * 500)
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        link = project_dir(project) / "results/big.nc"
        assert link.is_symlink()
        assert not link.exists()
        yield project, hub


def test_a_dangling_tier_link_lists_with_its_state_size_and_fetches_nothing(
    lazy_world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _hub = lazy_world

    listed = {e.name: e for e in list_workdir(project, "results")}

    assert listed["big.nc"].kind == "file"
    assert listed["big.nc"].size == 500
    assert not (project_dir(project) / "results/big.nc").exists()


def test_opening_a_dangling_tier_link_fetches_it_once_then_reads_it(
    lazy_world,
) -> None:
    project, _hub = lazy_world
    link = project_dir(project) / "results/big.nc"
    assert not link.exists()

    first = resolve_visible(project, "results/big.nc", must_exist=True, fetch=True)
    second = resolve_visible(project, "results/big.nc", must_exist=True, fetch=True)

    assert first == second
    assert first.read_bytes() == b"b" * 500
    assert link.exists()


def test_a_blob_the_bucket_lacks_stays_a_404(lazy_world) -> None:
    project, _hub = lazy_world
    link = project_dir(project) / "results/gone.nc"
    digest = "f" * 64
    link.symlink_to(Path(tier_root(str(store_dir()))) / "objects" / digest[:2] / digest)

    with pytest.raises(NotFoundError):
        resolve_visible(project, "results/gone.nc", must_exist=True, fetch=True)


def test_peek_of_a_dangling_tier_link_reports_it_present_and_fetches_nothing(
    lazy_world, store_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.projects import files

    db, _user, _project = store_env
    project, _hub = lazy_world

    (state,) = files.peek(db, project, ["results/big.nc"])

    assert (state.state, state.size) == ("present", 500)
    assert not (project_dir(project) / "results/big.nc").exists()


def test_scan_networks_lists_a_dangling_tier_link_without_fetching(
    lazy_world, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.workdir.networks import scan_networks

    project, _hub = lazy_world

    scan = scan_networks(project)

    assert [(s.path, s.size) for s in scan.sources] == [("results/big.nc", 500)]


def test_a_directory_archive_walk_fetches_and_keeps_a_dangling_tier_link(
    lazy_world,
) -> None:
    project, _hub = lazy_world
    listed = tree.walk_visible(project, "results")

    assert [(rel, target.read_bytes()) for rel, target in listed] == [
        ("big.nc", b"b" * 500)
    ]


def test_a_walk_without_fetch_keeps_a_dangling_tier_link(lazy_world) -> None:
    project, _hub = lazy_world

    listed = tree.walk_visible(project, "results", fetch=False)

    assert [rel for rel, _target in listed] == ["big.nc"]
    assert not (project_dir(project) / "results/big.nc").exists()


def test_the_network_sniff_fetches_a_dangling_tier_link(lazy_world) -> None:
    from pypsa_app.backend.services.networks import reconcile
    from pypsa_app.backend.workdir.networks import scan_networks

    project, _hub = lazy_world
    (source,) = scan_networks(project).sources
    link = project_dir(project) / "results/big.nc"
    assert not link.exists()

    reconcile._sniff(project, source)

    assert link.read_bytes() == b"b" * 500


def test_binding_a_chart_on_a_dangling_tier_link_fetches_nothing(
    lazy_world, store_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.charts import bind

    db, _user, _project = store_env
    project, _hub = lazy_world

    (bound,) = bind._bind_files(db, project, [("results/big.nc",)])

    assert not (project_dir(project) / "results/big.nc").exists()
    digest = hashlib.sha256(b"b" * 500).hexdigest()
    assert bound.version == bind._combine(("results/big.nc",), [digest])


def test_verify_evidence_counts_a_dangling_tier_link_present_without_fetching(
    lazy_world, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.store.verify_evidence import workdir_evidence

    project, _hub = lazy_world

    (entry,) = workdir_evidence(
        project, [{"stage": "solved", "path": "results/big.nc"}]
    )

    assert entry["present"] is True
    assert entry["hash"] == hashlib.sha256(b"b" * 500).hexdigest()
    assert not (project_dir(project) / "results/big.nc").exists()


@pytest.fixture
def ssh_site(store_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A local-mode project over one slurm-ssh backend, a link to `digest` dangling."""
    import hashlib

    if shutil.which("rsync") is None:
        pytest.skip("rsync is not installed")

    import yaml

    from pypsa_app.backend.services.projects import publish  # noqa: F401
    from tests.support.runner import build_slurm_transport

    _db, _user, project = store_env
    _transport, spec = build_slurm_transport(tmp_path, monkeypatch)
    backends = tmp_path / "backends.yaml"
    backends.write_text(yaml.safe_dump({"backends": [spec.model_dump()]}))
    settings_override(runs={"backends_file": str(backends)})
    data = b"held on the cluster"
    digest = hashlib.sha256(data).hexdigest()
    site = tmp_path / "remote" / ".cache" / "objects" / digest[:2] / digest
    site.parent.mkdir(parents=True)
    site.write_bytes(data)
    link = project_dir(project) / "resources/big.nc"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(Path(tier_root(str(store_dir()))) / "objects" / digest[:2] / digest)
    return project, link, site, tmp_path / "shims", data


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_dangling_retrieved_link_opens_through_the_cluster_that_holds_it(
    ssh_site,
) -> None:
    project, link, _site, _shims, data = ssh_site

    path = resolve_visible(project, "resources/big.nc", must_exist=True, fetch=True)

    assert path.read_bytes() == data
    assert link.read_bytes() == data


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_an_unreachable_cluster_asks_to_wait_and_keeps_the_link(ssh_site) -> None:
    from pypsa_app.backend.errors import UnavailableError

    project, link, _site, shims, _data = ssh_site
    (shims / "ssh").write_text("#!/bin/bash\necho refused >&2\nexit 255\n")

    with pytest.raises(UnavailableError, match="open it again once the cluster"):
        resolve_visible(project, "resources/big.nc", must_exist=True, fetch=True)

    assert link.is_symlink()


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_blob_gone_from_the_cluster_drops_its_link(ssh_site) -> None:
    from pypsa_app.backend.errors import BlobGoneError

    project, link, site, _shims, _data = ssh_site
    site.unlink()

    with pytest.raises(BlobGoneError, match="next run retrieves it again"):
        resolve_visible(project, "resources/big.nc", must_exist=True, fetch=True)

    assert not link.is_symlink()
    assert "big.nc" not in {e.name for e in list_workdir(project, "resources")}


def test_a_cached_walk_entry_of_an_old_blob_is_not_used_after_a_rematerialisation(
    store_env,
) -> None:
    _db, _user, project = store_env
    objects = Path(tier_root(str(store_dir()))) / "objects"
    old, new = "a" * 64, "b" * 64
    link = project_dir(project) / "results/big.nc"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(objects / old[:2] / old)
    save_state(project_dir(project), 1, {"results/big.nc": [1, 500, 7, old]})
    cached = load_state(project_dir(project))[1]

    link.unlink()
    link.symlink_to(objects / new[:2] / new)
    save_state(project_dir(project), 2, {"results/big.nc": [1, 900, 8, new]})

    size, mtime = visible_stat(
        project, "results/big.nc", link.resolve(), lambda: cached
    )

    assert (size, mtime) == (900, 8)


def test_peek_on_a_link_ahead_of_its_walk_row_does_not_raise(store_env) -> None:
    from pypsa_app.backend.services.projects import files

    _db, _user, project = store_env
    objects = Path(tier_root(str(store_dir()))) / "objects"
    old, new = "a" * 64, "b" * 64
    link = project_dir(project) / "results/big.nc"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(objects / new[:2] / new)
    # The materializer placed the new link, the walk row still names the old blob.
    save_state(project_dir(project), 1, {"results/big.nc": [1, 500, 7, old]})

    (state,) = files.peek_on_disk(project, ["results/big.nc"], None)

    assert state.state in {"missing", "present"}


def test_scan_networks_keeps_a_source_whose_link_is_ahead_of_its_walk_row(
    store_env,
) -> None:
    from pypsa_app.backend.workdir.networks import scan_networks

    _db, _user, project = store_env
    objects = Path(tier_root(str(store_dir()))) / "objects"
    old, new = "a" * 64, "b" * 64
    link = project_dir(project) / "results/net.nc"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(objects / new[:2] / new)
    # The materializer placed the new link, the walk row still names the old blob.
    save_state(project_dir(project), 1, {"results/net.nc": [1, 500, 7, old]})

    found = scan_networks(project)

    assert "results/net.nc" in {s.path for s in found.sources}
