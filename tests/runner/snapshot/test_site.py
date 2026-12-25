"""The site step: materialise, propose and deliver around a control directory."""

from __future__ import annotations

import hashlib
import json
import os
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import Producer, StoreError, publish
from runner.plugin.pypsa_app_snapshot.__main__ import main
from runner.plugin.pypsa_app_snapshot._client import BlobMissing, RowsFileStore
from runner.plugin.pypsa_app_snapshot._site import deliver, materialise_site, propose
from runner.plugin.pypsa_app_snapshot._walk import tier_object
from tests.support.fakes.storeapi import PROJECT, TOKEN
from tests.support.git import git
from tests.support.site_tier import stock

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def seed(tmp_path: Path, store: HttpStore) -> None:
    """Publish `a.txt` as version 1 from another workdir."""
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a.txt", b"alpha")
    publish(src, tmp_path / "srctier", store, base=None, producer=Producer("write"))


def seed_checkout(tmp_path: Path, store: HttpStore) -> None:
    """Publish a checkout with a tracked file and link, and an untracked file."""
    src = tmp_path / "src"
    src.mkdir()
    put(src, "config.yaml", b"scenario: a\n")
    (src / "current.yaml").symlink_to("results/later.yaml")
    git("init", "-q", cwd=src)
    git("add", "config.yaml", "current.yaml", cwd=src)
    git("commit", "-qm", "i", cwd=src)
    put(src, "upload.csv", b"1,2\n")
    publish(src, tmp_path / "srctier", store, base=None, producer=Producer("write"))


def test_a_site_materialise_brings_the_files_and_links_but_no_git(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    seed_checkout(tmp_path, store)
    # A site never needs the history, so a lost bundle does not stop it.
    bundle = api.snapshots[PROJECT][-1]["bundle_hash"]
    api.blobs.pop(bundle, None)
    api.chunks.pop(bundle, None)

    materialise_site(workdir, tier, store)

    assert not (workdir / ".git").exists()
    assert (workdir / "config.yaml").read_bytes() == b"scenario: a\n"
    assert not (workdir / "config.yaml").is_symlink()
    assert (workdir / "upload.csv").is_symlink()
    assert (workdir / "upload.csv").read_bytes() == b"1,2\n"
    # Dangling, so the snapshot holds it on the header and not as an entry.
    assert str((workdir / "current.yaml").readlink()) == "results/later.yaml"


def test_a_site_proposal_carries_no_git_state(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    seed_checkout(tmp_path, store)
    materialise_site(workdir, tier, store)
    # A repository the run made itself stays on the site.
    git("init", "-q", cwd=workdir)

    path = propose(workdir, tier, tmp_path / "c", run_id="r1", project_id=PROJECT)

    git_fields = {
        "bundle_hash",
        "refs_digest",
        "origin_url",
        "pinned_ref",
        "git_sha",
        "tracked_links",
    }
    assert not git_fields & set(json.loads(path.read_text()))


def test_propose_writes_the_document_and_the_blobs_without_network(
    workdir: Path, tier: Path, tmp_path: Path, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "skip/x.bin", b"x")
    control = tmp_path / "control"

    path = propose(
        workdir, tier, control, run_id="r1", project_id=PROJECT, exclude=("skip",)
    )

    doc = json.loads(path.read_text())
    assert path == control / "proposal.json"
    assert (doc["project_id"], doc["run_id"], doc["base_version"]) == (PROJECT, "r1", 0)
    assert [f["path"] for f in doc["files"]] == ["a.txt"]
    assert doc["blobs"] == [{"hash": sha(b"alpha"), "size": 5}]
    assert tier_object(tier, sha(b"alpha")).read_bytes() == b"alpha"
    assert api.requests == []


def test_propose_after_materialise_names_the_base(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    seed(tmp_path, store)
    assert materialise_site(workdir, tier, store) == 1
    put(workdir, "b.txt", b"beta")

    path = propose(workdir, tier, tmp_path / "c", run_id="r1", project_id=PROJECT)

    doc = json.loads(path.read_text())
    assert doc["base_version"] == 1
    assert doc["blobs"] == [{"hash": sha(b"beta"), "size": 4}]
    assert sorted(f["path"] for f in doc["files"]) == ["a.txt", "b.txt"]


def test_materialise_site_without_a_snapshot_marks_version_zero(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "keep.txt", b"k")
    assert materialise_site(workdir, tier, store) == 0
    assert (workdir / "keep.txt").read_bytes() == b"k"
    marker = workdir / ".pypsa-app" / "state" / "snapshot.json"
    assert json.loads(marker.read_text()) == {"version": 0}


def test_materialise_site_prints_progress_and_leaves_lazy_paths_dangling(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a.txt", b"alpha")
    put(src, "data/big.bin", b"bigbig")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))

    materialise_site(workdir, tier, store, lazy=("data",))

    assert "materialise: fetched 1/1" in capsys.readouterr().out
    assert (workdir / "data/big.bin").is_symlink()
    assert not (workdir / "data/big.bin").exists()


def test_propose_after_a_lazy_materialise_skips_the_unfetched_rows(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a.txt", b"alpha")
    put(src, "data/big.bin", b"bigbig")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))
    materialise_site(workdir, tier, store, lazy=("data",))

    path = propose(workdir, tier, tmp_path / "c", run_id="r1", project_id=PROJECT)

    doc = json.loads(path.read_text())
    assert doc["blobs"] == []
    assert "data/big.bin" in [f["path"] for f in doc["files"]]


def test_propose_puts_a_rebuilt_retrieved_file_into_the_tier(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    tier = tmp_path / "tier"
    digest = hashlib.sha256(b"cutout").hexdigest()
    rows = tmp_path / "rows.json"
    row = {"path": "cutouts/c.nc", "hash": digest, "size": 6}
    rows.write_text(
        json.dumps(
            {
                "version": 3,
                "base_version": 2,
                "cause": "write",
                "git_sha": None,
                "tracked_links": {},
                "files": [{**row, "mtime_ns": None, "mode": None, "tracked": False}],
            }
        )
    )
    materialise_site(workdir, tier, RowsFileStore(rows), retrieved=["cutouts"])
    assert not (workdir / "cutouts" / "c.nc").exists()
    put(workdir, "cutouts/c.nc", b"cutout")

    path = propose(workdir, tier, tmp_path / "control", run_id="r1", project_id="p")

    assert tier_object(tier, digest).exists()
    assert json.loads(path.read_text())["blobs"] == []


def run_and_propose(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> Path:
    seed(tmp_path, store)
    materialise_site(workdir, tier, store)
    put(workdir, "b.txt", b"beta")
    control = tmp_path / "c"
    propose(workdir, tier, control, run_id="r1", project_id=PROJECT)
    return control


def test_deliver_uploads_listed_blobs_posts_once_and_renames(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    api.requests.clear()
    posts = len(api.snapshot_posts)

    result = deliver(control, tier, store)

    assert (result["version"], result["written"], result["merged"]) == (2, True, False)
    assert len(api.snapshot_posts) == posts + 1
    assert api.snapshot_posts[-1]["base_version"] == 1
    assert api.published(sha(b"beta"))
    assert not (control / "proposal.json").exists()
    assert json.loads((control / "delivered.json").read_text())["version"] == 2
    uploads = [r for r in api.requests if r[0] == "POST" and r[1].endswith("/uploads")]
    assert len(uploads) == 1


def test_a_second_deliver_does_nothing(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    deliver(control, tier, store)
    api.requests.clear()

    assert deliver(control, tier, store) == {}
    assert api.requests == []


def test_a_corrupt_proposal_fails_deliver_loudly(
    tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    control = tmp_path / "c"
    control.mkdir()
    (control / "proposal.json").write_text("{not json")

    with pytest.raises(ValueError, match="property name"):
        deliver(control, tier, store)


def test_a_failing_hub_leaves_the_proposal(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    api.fail = 500

    with pytest.raises(StoreError):
        deliver(control, tier, store)

    assert (control / "proposal.json").exists()
    assert not (control / "delivered.json").exists()


@pytest.mark.parametrize("token", [None, ""])
def test_a_missing_host_or_token_fails_delivery_and_keeps_the_proposal(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    capsys: pytest.CaptureFixture[str],
    token: str | None,
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    token_file = tmp_path / "token"
    if token is not None:
        token_file.write_text(token)

    code = main(
        [
            "deliver",
            "--control",
            str(control),
            "--tier",
            str(tier),
            "--host",
            "http://example.invalid",
            "--token-file",
            str(token_file),
            "--project",
            PROJECT,
        ]
    )
    no_host = main(["deliver", "--control", str(control), "--tier", str(tier)])

    assert (code, no_host) == (1, 1)
    err = capsys.readouterr().err
    assert "deliver: no token" in err
    assert "deliver: --host is required" in err
    assert (control / "proposal.json").exists()


def test_cli_delivers_with_a_host_and_token(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")

    code = main(
        [
            "deliver",
            "--control",
            str(control),
            "--tier",
            str(tier),
            "--host",
            api.host,
            "--token-file",
            str(token_file),
            "--project",
            PROJECT,
        ]
    )

    assert code == 0
    assert (control / "delivered.json").exists()


def rows_file(
    path: Path,
    files: dict[str, bytes],
    meta: dict[str, dict[str, int]] | None = None,
) -> Path:
    """A rows file with the JSON shape of `GET /projects/{id}/snapshots/current`."""
    path.write_text(
        json.dumps(
            {
                "version": 3,
                "base_version": 2,
                "cause": "write",
                "git_sha": None,
                "tracked_links": {},
                "files": [
                    {
                        "path": rel,
                        "hash": sha(data),
                        "size": len(data),
                        "mtime_ns": None,
                        "mode": None,
                        "tracked": False,
                        **(meta or {}).get(rel, {}),
                    }
                    for rel, data in files.items()
                ],
            }
        )
    )
    return path


def test_rows_file_store_serves_rows_and_refuses_the_rest(
    tmp_path: Path,
) -> None:
    store = RowsFileStore(rows_file(tmp_path / "rows.json", {"a.txt": b"alpha"}))

    snapshot = store.snapshot(None)

    assert snapshot is not None
    assert [f.path for f in snapshot.files] == ["a.txt"]
    with pytest.raises(BlobMissing):
        store.fetch(sha(b"alpha"), tmp_path / "out")
    with pytest.raises(StoreError):
        store.request_upload(sha(b"alpha"), 5)
    with pytest.raises(StoreError):
        store.publish(snapshot.header, snapshot.files, snapshot.entries)


def test_materialise_from_a_rows_file_yields_the_tree_and_the_base(
    workdir: Path, tier: Path, tmp_path: Path
) -> None:
    files = {"a.txt": b"alpha", "d/b.txt": b"beta"}
    stock(tier, b"alpha")
    stock(tier, b"beta")
    rows = rows_file(tmp_path / "rows.json", files)

    version = materialise_site(workdir, tier, RowsFileStore(rows))

    assert version == 3
    assert (workdir / "a.txt").read_bytes() == b"alpha"
    assert (workdir / "d/b.txt").read_bytes() == b"beta"
    assert (workdir / ".pypsa-app" / "state" / "base.json").exists()


def test_a_missing_blob_under_a_retrieved_prefix_leaves_the_path_absent(
    workdir: Path, tier: Path, tmp_path: Path
) -> None:
    stock(tier, b"alpha")
    rows = rows_file(tmp_path / "rows.json", {"a.txt": b"alpha", "results/o.nc": b"o"})

    code = main(
        [
            *["materialise", "--workdir", str(workdir), "--tier", str(tier)],
            *["--rows", str(rows), "--retrieved", "results"],
        ]
    )

    assert code == 0
    assert (workdir / "a.txt").read_bytes() == b"alpha"
    assert not (workdir / "results/o.nc").is_symlink()
    assert not (workdir / "results/o.nc").exists()


def test_a_missing_retrieved_blob_keeps_a_copy_sharing_its_hash(
    workdir: Path, tier: Path, tmp_path: Path
) -> None:
    stock(tier, b"same")
    first = rows_file(
        tmp_path / "rows1.json",
        {"run.sh": b"same"},
        {"run.sh": {"mode": 0o755, "mtime_ns": 1_000_000_000}},
    )
    materialise_site(workdir, tier, RowsFileStore(first))
    tier_object(tier, sha(b"same")).unlink()
    rows = rows_file(
        tmp_path / "rows2.json",
        {"run.sh": b"same", "results/o": b"same"},
        {"run.sh": {"mode": 0o755, "mtime_ns": 1_000_000_000}},
    )

    code = main(
        [
            *["materialise", "--workdir", str(workdir), "--tier", str(tier)],
            *["--rows", str(rows), "--retrieved", "results"],
        ]
    )

    assert code == 0
    assert (workdir / "run.sh").read_bytes() == b"same"
    assert not (workdir / "results/o").exists()


def test_a_kept_optional_copy_survives_its_missing_blob(
    workdir: Path, tier: Path, tmp_path: Path
) -> None:
    stock(tier, b"same")
    meta = {"results/o": {"mode": 0o755, "mtime_ns": 1_000_000_000}}
    rows = rows_file(tmp_path / "rows.json", {"results/o": b"same"}, meta)
    materialise_site(workdir, tier, RowsFileStore(rows), retrieved=["results"])
    tier_object(tier, sha(b"same")).unlink()

    materialise_site(workdir, tier, RowsFileStore(rows), retrieved=["results"])

    assert (workdir / "results/o").read_bytes() == b"same"


def test_the_missing_blob_error_names_the_required_path(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = rows_file(tmp_path / "rows.json", {"results/x": b"same", "a.txt": b"same"})

    code = main(
        [
            *["materialise", "--workdir", str(workdir), "--tier", str(tier)],
            *["--rows", str(rows), "--retrieved", "results"],
        ]
    )

    assert code == 1
    assert "for a.txt is not in the site tier" in capsys.readouterr().err


def test_a_missing_blob_elsewhere_exits_nonzero_with_the_message(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = rows_file(tmp_path / "rows.json", {"a.txt": b"alpha"})

    code = main(
        [
            *["materialise", "--workdir", str(workdir), "--tier", str(tier)],
            *["--rows", str(rows), "--retrieved", "results"],
        ]
    )

    assert code == 1
    assert (
        f"materialise: blob {sha(b'alpha')} for a.txt is not in the site tier"
        in capsys.readouterr().err
    )


def test_an_existing_mirror_file_is_adopted_into_the_tier(
    workdir: Path, tier: Path, tmp_path: Path
) -> None:
    put(workdir, "a.txt", b"alpha")
    rows = rows_file(tmp_path / "rows.json", {"a.txt": b"alpha"})

    materialise_site(workdir, tier, RowsFileStore(rows))

    assert tier_object(tier, sha(b"alpha")).read_bytes() == b"alpha"
    assert (workdir / "a.txt").read_bytes() == b"alpha"


def test_propose_runs_without_a_host_or_token(
    workdir: Path, tier: Path, tmp_path: Path
) -> None:
    put(workdir, "a.txt", b"alpha")
    control = tmp_path / "control"

    code = main(
        [
            *["propose", "--workdir", str(workdir), "--tier", str(tier)],
            *["--control", str(control), "--project", PROJECT, "--run-id", "r1"],
        ]
    )

    assert code == 0
    assert (control / "proposal.json").exists()


def test_propose_and_deliver_carry_entries_skips_and_conflicts(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    (workdir / "empty").mkdir()
    (workdir / "link").symlink_to("a.txt")
    (workdir / "dangling").symlink_to("nowhere")
    api.conflicts = ["a.txt"]
    control = tmp_path / "control"

    propose(workdir, tier, control, run_id="r1", project_id=PROJECT)
    proposal = json.loads((control / "proposal.json").read_text())
    assert {e["path"] for e in proposal["entries"]} == {"empty", "link"}
    assert proposal["skipped"] == [{"path": "dangling", "reason": "dangling"}]

    deliver(control, tier, store)

    assert {e["path"] for e in api.snapshot_posts[-1]["entries"]} == {"empty", "link"}
    delivered = json.loads((control / "delivered.json").read_text())
    assert delivered["conflicts"] == ["a.txt"]
    assert delivered["skipped"] == proposal["skipped"]


def test_a_site_materialise_keeps_folders_and_links_in_the_proposal_base(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a/b.txt", b"alpha")
    (src / "empty").mkdir()
    (src / "latest").symlink_to("a/b.txt")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))

    version = materialise_site(workdir, tier, store)

    base = json.loads((workdir / ".pypsa-app/state/base.json").read_text())
    assert {e["path"] for e in base["entries"]} == {"empty", "latest"}
    assert (workdir / "empty").is_dir()
    assert (workdir / "latest").is_symlink()
    control = tmp_path / "control"
    path = propose(workdir, tier, control, run_id="r1", project_id=PROJECT)
    document = json.loads(path.read_text())
    assert document["base_version"] == version
    assert {e["path"] for e in document["entries"]} == {"empty", "latest"}


def test_a_site_materialise_holds_the_refused_entry_in_the_proposal(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a/b.txt", b"alpha")
    (src / "latest").symlink_to("a/b.txt")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))
    (workdir / "latest").mkdir()
    (workdir / "latest" / "untracked.txt").write_text("u")

    version = materialise_site(workdir, tier, store)

    base = json.loads((workdir / ".pypsa-app/state/base.json").read_text())
    assert base["held"] == ["latest"]
    marker = json.loads((workdir / ".pypsa-app/state/snapshot.json").read_text())
    assert marker == {"version": version}
    path = propose(workdir, tier, tmp_path / "control", run_id="r1", project_id=PROJECT)
    document = json.loads(path.read_text())
    assert document["base_version"] == version
    assert document["held"] == ["latest"]
    assert [f["path"] for f in document["files"]] == ["a/b.txt"]


def test_a_refused_entry_survives_the_runs_publication(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a/b.txt", b"alpha")
    (src / "latest").symlink_to("a/b.txt")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))
    (workdir / "latest").mkdir()
    (workdir / "latest" / "untracked.txt").write_text("u")
    materialise_site(workdir, tier, store)
    control = tmp_path / "control"
    propose(workdir, tier, control, run_id="r1", project_id=PROJECT)

    deliver(control, tier, store)

    current = store.snapshot(None)
    assert current is not None
    assert "latest" in {e.path for e in current.entries}
    assert "latest/untracked.txt" not in {f.path for f in current.files}


def test_repro_held_path_beneath_a_walked_file_row(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a/b.txt", b"alpha")
    (src / "d" / "empty").mkdir(parents=True)
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))
    blob = tier_object(tier, sha(b"local"))
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"local")
    (workdir / "d").symlink_to(os.path.relpath(blob, workdir))

    materialise_site(workdir, tier, store)

    path = propose(workdir, tier, tmp_path / "control", run_id="r1", project_id=PROJECT)
    document = json.loads(path.read_text())
    held = document["held"]
    paths = {f["path"] for f in document["files"]} | {
        e["path"] for e in document["entries"]
    }
    assert not any(h.startswith(p + "/") for h in held for p in paths), (held, paths)
