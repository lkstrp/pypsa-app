"""Publishing a workdir through the store routes."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.schemas.limits import PATH_MAX, PathText
from pypsa_app.backend.schemas.store import LinkTarget
from runner.plugin.pypsa_app_snapshot import (
    GitBase,
    StoreError,
    materialise,
    tier_object,
)
from runner.plugin.pypsa_app_snapshot import _gitbundle as gitbundle
from runner.plugin.pypsa_app_snapshot._publish import Producer, publish
from tests.support.file_names import skip_if_name_refused
from tests.support.folder_swap import swap_while_hashing
from tests.support.git import git
from tests.support.gitstate import (
    PIN_BYTES,
    commit_file,
    commit_on_app_ref,
    git_state,
    pinned_clone,
)
from tests.support.nested_repo import plant_filter
from tests.support.snapshot_tree import link_tree

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot._client import HttpStore, Snapshot
    from tests.support.fakes.storeapi import FakeStoreApi

PRODUCER = Producer(cause="write")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)


def test_publish_uploads_only_missing_blobs_then_the_next_version(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "dir/b.txt", b"beta")
    api.blobs[sha(b"alpha")] = b"alpha"

    first = publish(workdir, tier, store, base=None, producer=PRODUCER)
    assert (first.version, first.written, first.uploaded) == (1, True, 1)
    assert api.blobs[sha(b"beta")] == b"beta"

    put(workdir, "dir/c.txt", b"gamma")
    base = store.snapshot(None)
    assert base is not None
    second = publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert (second.version, second.written, second.uploaded) == (2, True, 1)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.version == 2
    assert {f.path: f.hash for f in current.files} == {
        "a.txt": sha(b"alpha"),
        "dir/b.txt": sha(b"beta"),
        "dir/c.txt": sha(b"gamma"),
    }
    assert len(api.snapshots[store.project_id]) == 2


def test_an_unchanged_tree_publishes_nothing(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    api.requests.clear()

    again = publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert (again.version, again.written, again.uploaded) == (1, False, 0)
    assert api.requests == []


def test_a_chunked_blob_is_uploaded_in_parts(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    data = b"0123456789abcdefghij"  # 20 bytes over 8-byte parts
    put(workdir, "big.bin", data)

    publish(workdir, tier, store, base=None, producer=PRODUCER)
    assert sha(data) in api.chunks
    assert api.blob_bytes(sha(data)) == data


def test_publish_proposes_from_base_without_a_version(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    put(workdir, "a.txt", b"another")
    base = store.snapshot(None)

    publish(workdir, tier, store, base=base, producer=PRODUCER)

    sent = api.snapshot_posts
    assert ["version" in b for b in sent] == [False, False]
    assert [b["base_version"] for b in sent] == [0, 1]


def test_publish_reports_a_merge(workdir: Path, tier: Path, store: HttpStore) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    put(workdir, "b.txt", b"beta")
    publish(workdir, tier, store, base=store.snapshot(1), producer=PRODUCER)
    put(workdir, "c.txt", b"gamma")

    stale = publish(workdir, tier, store, base=store.snapshot(1), producer=PRODUCER)

    assert (stale.version, stale.merged) == (3, True)


def test_a_folder_swapped_for_a_host_link_while_hashing_publishes_nothing_of_it(
    workdir: Path,
    tier: Path,
    store: HttpStore,
    api: FakeStoreApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside = tmp_path / "outside"
    for name in ("a.txt", "b.txt"):
        put(workdir, f"data/{name}", b"ours")
        put(outside, name, b"host")
    put(outside, "secret.txt", b"host")
    swap_while_hashing(monkeypatch, workdir / "data", outside)

    # The upload reads by path and refuses bytes other than the walked ones.
    with contextlib.suppress(StoreError, OSError):
        publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert (workdir / "data").is_symlink()
    assert b"host" not in api.blobs.values()
    assert "secret.txt" not in json.dumps(api.snapshot_posts)


def test_publish_excludes_the_given_patterns(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "scratch/x.bin", b"x")

    publish(workdir, tier, store, base=None, producer=PRODUCER, exclude=("scratch",))

    snap = store.snapshot(None)
    assert [f.path for f in snap.files] == ["a.txt"]


def test_git_history_is_bundled_and_the_bundle_reused(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    put(workdir, "a.txt", b"alpha")
    git("add", "a.txt", cwd=workdir)
    git("commit", "-qm", "init", cwd=workdir)
    git("update-ref", "refs/pypsa-app/anchor", "HEAD", cwd=workdir)

    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    assert base is not None
    assert base.header.bundle_hash is not None
    assert api.blob_size(base.header.bundle_hash)
    assert base.header.refs_digest is not None
    assert not any(f.path.startswith(".git/") for f in base.files)

    kept = workdir / ".pypsa-app/state/bundle.git"
    before = kept.stat().st_ino
    put(workdir, "b.txt", b"beta")
    publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert kept.stat().st_ino == before
    again = store.snapshot(None)
    assert again is not None
    assert (again.header.version, again.header.bundle_hash) == (
        2,
        base.header.bundle_hash,
    )


def test_the_body_carries_folders_and_in_project_links(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi, tmp_path: Path
) -> None:
    link_tree(workdir, tmp_path, file_mtime_ns=1_600_000_000 * 10**9)

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.written
    posted = {e["path"]: e for e in api.snapshot_posts[-1]["entries"]}
    assert set(posted) == {"results/plots", "latest", "abs"}
    assert posted["results/plots"]["kind"] == "dir"
    assert posted["latest"]["target"] == "results/2026-12-01"
    assert posted["abs"]["target"] == "results/2026-12-01/a.csv"
    assert [f["path"] for f in api.snapshot_posts[-1]["files"]] == [
        "results/2026-12-01/a.csv"
    ]


def test_skipped_paths_are_listed_with_their_reason_and_the_publish_succeeds(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi, tmp_path: Path
) -> None:
    link_tree(workdir, tmp_path, file_mtime_ns=1_600_000_000 * 10**9)

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.version == 1
    assert {(s.path, s.reason) for s in result.skipped} == {
        ("out", "outside_root"),
        ("dangling", "dangling"),
        ("pipe", "special"),
    }


LONG_PATH = f"{'d' * 200}/{'e' * 200}/{'f' * 111}"
NOT_UTF8 = os.fsdecode(b"bad\xff")


def nest(root: Path, depth: int) -> None:
    """Nest `depth` folders named `n` under `root`.

    One at a time, as `mkdir(parents=True)` recurses.
    """
    for _ in range(depth):
        root /= "n"
        root.mkdir(exist_ok=True)


def test_paths_the_store_cannot_hold_are_skipped_and_the_rest_publishes(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "ok.txt", b"ok")
    put(workdir, LONG_PATH, b"long")
    with skip_if_name_refused():
        put(workdir, NOT_UTF8, b"name")
        put(workdir, f"{NOT_UTF8}.d/under", b"under")
        nest(workdir, 1000)
    # The store's limit on a path ends the walk at the 257th level.
    too_deep = "/".join("n" * 257)

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.version == 1
    assert {(s.path, s.reason) for s in result.skipped} == {
        (LONG_PATH, "invalid"),
        (NOT_UTF8, "invalid"),
        (f"{NOT_UTF8}.d", "invalid"),
        (too_deep, "invalid"),
    }
    assert [f["path"] for f in api.snapshot_posts[-1]["files"]] == ["ok.txt"]


def test_a_link_whose_target_the_store_cannot_hold_is_skipped(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "ok.txt", b"ok")
    with skip_if_name_refused():
        put(workdir, NOT_UTF8, b"name")
        (workdir / "to-bad-name").symlink_to(NOT_UTF8)
        nest(workdir, 600)
        # A destination of 1199 characters, over the store's limit on a link target.
        (workdir / "to-deep").symlink_to("/".join("n" * 600))

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.version == 1
    assert {(s.path, s.reason) for s in result.skipped} == {
        (NOT_UTF8, "invalid"),
        ("to-bad-name", "invalid"),
        ("to-deep", "invalid"),
        ("/".join("n" * 257), "invalid"),
    }
    assert "link" not in {e["kind"] for e in api.snapshot_posts[-1]["entries"]}


def test_a_committed_name_that_is_not_utf8_does_not_fail_the_publish(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    committed(workdir, "ok.txt")
    with skip_if_name_refused():
        put(workdir, NOT_UTF8, b"name")
    git("add", NOT_UTF8, cwd=workdir)
    git("commit", "-qm", "name", cwd=workdir)

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.version == 1
    assert [(s.path, s.reason) for s in result.skipped] == [(NOT_UTF8, "invalid")]


def test_a_folder_holding_only_a_fifo_stays_a_dir_entry(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    (workdir / "fifos").mkdir()
    os.mkfifo(workdir / "fifos/pipe")

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert [e["path"] for e in api.snapshot_posts[-1]["entries"]] == ["fifos"]
    assert [(s.path, s.reason) for s in result.skipped] == [("fifos/pipe", "special")]


def test_a_new_empty_folder_is_the_only_change_that_publishes(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    assert base is not None
    assert not publish(workdir, tier, store, base=base, producer=PRODUCER).written

    (workdir / "empty").mkdir()
    result = publish(workdir, tier, store, base=base, producer=PRODUCER)

    assert (result.version, result.written) == (2, True)
    again = store.snapshot(None)
    assert again is not None
    assert [e.path for e in again.entries] == ["empty"]


def test_the_stores_conflicts_reach_the_result(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    api.conflicts = ["a.txt"]

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.conflicts == ("a.txt",)


def committed(workdir: Path, *names: str) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    for name in names:
        put(workdir, name, name.encode())
    git("add", *names, cwd=workdir)
    git("commit", "-qm", "init", cwd=workdir)


def test_rows_say_whether_head_tracks_them_and_the_header_names_the_commit(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    committed(workdir, "a.txt")
    put(workdir, "staged.txt", b"staged")
    git("add", "staged.txt", cwd=workdir)
    put(workdir, "new.txt", b"new")

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    assert {f.path: f.tracked for f in current.files} == {
        "a.txt": True,
        "new.txt": False,
        "staged.txt": False,
    }
    assert current.header.git_sha == git("rev-parse", "HEAD", cwd=workdir)


def test_a_publish_that_corrects_only_a_tracked_flag_writes_a_version(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    committed(workdir, "a.txt")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    api.snapshots[store.project_id][-1]["files"][0]["tracked"] = False

    again = publish(workdir, tier, store, base=store.snapshot(None), producer=PRODUCER)

    assert again.written is True
    current = store.snapshot(None)
    assert current is not None
    assert [f.tracked for f in current.files] == [True]


def test_an_unchanged_checkout_publishes_nothing(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    committed(workdir, "a.txt")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    api.requests.clear()

    again = publish(workdir, tier, store, base=base, producer=PRODUCER)

    assert again.written is False
    assert api.requests == []


def test_a_carried_row_is_flagged_by_the_current_head(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    committed(workdir, "a.txt")
    put(workdir, "cutouts/c.nc", b"cutout")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    git("add", "cutouts/c.nc", cwd=workdir)
    git("commit", "-qm", "track the cutout", cwd=workdir)
    (workdir / "cutouts/c.nc").unlink()

    publish(
        workdir,
        tier,
        store,
        base=store.snapshot(None),
        producer=PRODUCER,
        keep_absent=["cutouts"],
    )

    current = store.snapshot(None)
    assert current is not None
    assert {f.path: f.tracked for f in current.files} == {
        "a.txt": True,
        "cutouts/c.nc": True,
    }


def test_every_in_project_link_of_head_is_listed_even_when_dangling(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    (workdir / "data").mkdir()
    (workdir / "data/later").symlink_to("../results/later.nc")
    (workdir / "outside").symlink_to("../elsewhere")
    git("add", "data/later", "outside", cwd=workdir)
    git("commit", "-qm", "links", cwd=workdir)

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.tracked_links == {"data/later": "../results/later.nc"}


def test_a_tracked_link_over_the_size_limits_is_left_out(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    folder = "/".join(["d" * 200] * 2)
    fits = f"{folder}/{'p' * (PATH_MAX - len(folder) - 1)}"
    # Longer than some file systems let a link's target be, so only git holds them.
    for path, size in ((fits, 1024), (f"{fits}p", 1), ("long", 1025)):
        blob = subprocess.check_output(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=workdir,
            input="t" * size,
            text=True,
        ).strip()
        info = f"120000,{blob},{path}"
        git("update-index", "--add", "--cacheinfo", info, cwd=workdir)
    git("commit", "-qm", "links", cwd=workdir)

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    links = current.header.tracked_links
    assert links == {fits: "t" * 1024}
    TypeAdapter(dict[PathText, LinkTarget]).validate_python(links)


def test_a_folder_without_git_publishes_empty_git_fields(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "a.txt", b"alpha")

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    header = current.header
    assert (header.git_sha, header.tracked_links) == (None, {})
    assert [f.tracked for f in current.files] == [False]


def test_a_repository_without_a_commit_publishes_empty_git_fields(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    put(workdir, "a.txt", b"alpha")

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    assert (current.header.git_sha, current.header.refs_digest) == (None, None)


def test_an_unreadable_repository_publishes_nothing(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    committed(workdir, "a.txt")
    (workdir / ".git" / "HEAD").unlink()

    with pytest.raises(gitbundle.GitError):
        publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert api.requests == []


def test_a_filter_the_repository_configures_never_runs(
    workdir: Path, tier: Path, store: HttpStore, tmp_path: Path
) -> None:
    committed(workdir, "f")
    ran = tmp_path / "ran"
    plant_filter(workdir, ran, ".")

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert not ran.exists()
    # Control, the filter is live for a git call that reads the working tree.
    git("status", cwd=workdir)
    assert ran.exists()


def test_a_tracked_name_the_snapshot_cannot_carry_does_not_fail_the_publish(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    (workdir / "back\\slash").symlink_to("a.txt")
    git("add", "--all", cwd=workdir)
    git("commit", "-qm", "odd link", cwd=workdir)

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.tracked_links == {}


def test_a_link_beneath_a_tracked_link_does_not_fail_the_publish(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)

    def plumb(*args: str, stdin: str = "") -> str:
        return subprocess.check_output(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=workdir,
            input=stdin,
            text=True,
        ).strip()

    # A tree only plumbing can write: `l` is both a link and a folder.
    blob = plumb("hash-object", "-w", "--stdin", stdin="a.txt")
    below = plumb("mktree", stdin=f"120000 blob {blob}\tm\n")
    rows = f"120000 blob {blob}\tl\n040000 tree {below}\tl\n"
    sha = plumb("commit-tree", "-m", "crafted", plumb("mktree", stdin=rows))
    plumb("update-ref", "HEAD", sha)

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.tracked_links == {"l": "a.txt"}


def test_a_tracked_link_on_an_excluded_path_does_not_fail_the_publish(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    git("init", "-q", "-b", "main", cwd=workdir)
    (workdir / ".snakemake").symlink_to("cache")
    (workdir / ".pixi").mkdir()
    (workdir / ".pixi/link").symlink_to("../a.txt")
    (workdir / "into").symlink_to(".git")
    git("add", "--force", ".snakemake", ".pixi/link", "into", cwd=workdir)
    git("commit", "-qm", "excluded links", cwd=workdir)

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.tracked_links == {}


@pytest.fixture
def templated(tmp_path: Path, api: FakeStoreApi) -> tuple[Path, GitBase]:
    """A checkout at its template's pin, and the template's bundle in the store."""
    repo, pin = pinned_clone(tmp_path)
    bundle = tmp_path / "template.bundle"
    gitbundle.create_bundle(repo, bundle)
    digest = gitbundle.refs_digest(repo)
    assert digest is not None
    return repo, GitBase(pin, api.add_file("tpl", bundle.read_bytes()), digest)


def _published(store: HttpStore) -> Snapshot:
    snap = store.snapshot(None)
    assert snap is not None
    return snap


def _restored(
    snap: Snapshot, base: str | None, tmp_path: Path, store: HttpStore
) -> Path:
    """The snapshot in an empty workdir with an empty tier, on the base named."""
    dest = tmp_path / "restored"
    dest.mkdir()
    header = replace(snap.header, base_bundle_hash=base)
    materialise(replace(snap, header=header), dest, tmp_path / "tier-2", store)
    return dest


def test_a_project_that_added_nothing_names_the_templates_bundle(
    templated: tuple[Path, GitBase], tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    repo, base = templated
    publish(repo, tier, store, base=None, producer=PRODUCER, git_base=base)
    first = _published(store)
    held = set(api.blobs) | set(api.chunks)
    put(repo, "f.txt", b"edited")

    result = publish(repo, tier, store, base=first, producer=PRODUCER, git_base=base)

    assert first.header.bundle_hash == base.bundle_hash
    assert (result.version, result.uploaded) == (2, 1)
    assert _published(store).header.bundle_hash == base.bundle_hash
    assert (set(api.blobs) | set(api.chunks)) - held == {sha(b"edited")}


def test_added_history_uploads_a_small_bundle_that_restores_on_the_base(
    templated: tuple[Path, GitBase],
    tmp_path: Path,
    tier: Path,
    store: HttpStore,
    api: FakeStoreApi,
) -> None:
    repo, base = templated
    git("switch", "-q", "-c", "work", cwd=repo)
    commit_file(repo, "a.txt", "a\n")
    commit_on_app_ref(repo, "history", "edited\n")

    publish(repo, tier, store, base=None, producer=PRODUCER, git_base=base)

    snap = _published(store)
    assert snap.header.bundle_hash != base.bundle_hash
    assert api.blob_size(snap.header.bundle_hash) < PIN_BYTES / 10
    dest = _restored(snap, base.bundle_hash, tmp_path, store)
    assert git_state(dest) == git_state(repo)


def test_the_base_bundle_is_downloaded_before_the_files_are_read(
    templated: tuple[Path, GitBase], tier: Path, store: HttpStore
) -> None:
    repo, base = templated
    commit_file(repo, "a.txt", "a\n")
    held = []

    @contextlib.contextmanager
    def reading() -> Generator[None]:
        held.append(tier_object(tier, base.bundle_hash).exists())
        yield

    publish(
        repo,
        tier,
        store,
        base=None,
        producer=PRODUCER,
        git_base=base,
        reading=reading(),
    )

    assert held == [True]


def test_a_project_without_a_base_restores_from_its_own_bundle(
    templated: tuple[Path, GitBase], tmp_path: Path, tier: Path, store: HttpStore
) -> None:
    repo, _base = templated
    commit_file(repo, "a.txt", "a\n")

    publish(repo, tier, store, base=None, producer=PRODUCER)

    dest = _restored(_published(store), None, tmp_path, store)
    assert git_state(dest) == git_state(repo)


def test_an_unshallowed_repo_keeps_its_older_history(
    templated: tuple[Path, GitBase], tmp_path: Path, tier: Path, store: HttpStore
) -> None:
    repo, base = templated
    git("fetch", "-q", "--unshallow", cwd=repo)
    commit_file(repo, "a.txt", "a\n")

    publish(repo, tier, store, base=None, producer=PRODUCER, git_base=base)

    # Full, so it restores without the base.
    dest = _restored(_published(store), None, tmp_path, store)
    state = git_state(dest)
    assert state == git_state(repo)
    assert state["shallow"] == []


def test_a_cached_full_bundle_is_not_reused_once_there_is_a_base(
    templated: tuple[Path, GitBase], tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    repo, base = templated
    commit_file(repo, "a.txt", "a\n")
    publish(repo, tier, store, base=None, producer=PRODUCER)
    full = _published(store)
    put(repo, "b.txt", b"beta")

    publish(repo, tier, store, base=full, producer=PRODUCER, git_base=base)

    thin = _published(store).header.bundle_hash
    assert api.blob_size(thin) < PIN_BYTES / 10 < api.blob_size(full.header.bundle_hash)
