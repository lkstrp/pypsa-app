"""The site step: materialise, propose and deliver around a control directory."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import (
    Producer,
    StoreError,
    _side_by_side,
    publish,
)
from runner.plugin.pypsa_app_snapshot.__main__ import main
from runner.plugin.pypsa_app_snapshot._site import deliver, materialise_site, propose
from runner.plugin.pypsa_app_snapshot._walk import tier_object
from tests.support.fakes.flaky import refusal
from tests.support.fakes.gate import gate_until_cancelled
from tests.support.fakes.storeapi import PROJECT, TOKEN
from tests.support.git import git

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Any

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.flaky import FakeClock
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


def propose_many(workdir: Path, tier: Path, control: Path, count: int) -> list[str]:
    """Propose `count` new files and return their digests."""
    for i in range(count):
        put(workdir, f"f{i:02}.txt", b"%02d" % i)
    propose(workdir, tier, control, run_id="r1", project_id=PROJECT)
    return [sha(b"%02d" % i) for i in range(count)]


def on_put(
    monkeypatch: pytest.MonkeyPatch, send: Callable[..., Any]
) -> list[urllib.request.Request]:
    """Route each blob PUT through `send(real, request)` and return the PUTs."""
    real = urllib.request.urlopen
    puts: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, **kwargs: Any) -> Any:
        if request.get_method() != "PUT":
            return real(request, **kwargs)
        puts.append(request)
        return send(lambda r: real(r, **kwargs), request)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return puts


def test_deliver_sends_up_to_eight_files_at_once(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    digests = propose_many(workdir, tier, tmp_path / "c", 24)
    lock = threading.Lock()
    # Breaks unless eight sends are in flight together.
    together = threading.Barrier(8, timeout=10)
    flying = [0]
    seen: list[int] = []

    def send(real: Callable[..., Any], request: urllib.request.Request) -> Any:
        with lock:
            flying[0] += 1
            seen.append(flying[0])
        together.wait()
        with lock:
            flying[0] -= 1
        return real(request)

    on_put(monkeypatch, send)

    deliver(tmp_path / "c", tier, store)

    assert max(seen) == 8
    assert set(digests) <= set(api.blobs)


def test_a_lasting_failure_stops_the_sending_and_a_second_deliver_sends_the_rest(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control = tmp_path / "c"
    digests = propose_many(workdir, tier, control, 40)
    refused = min(digests)
    broken = [True]
    cancelled = gate_until_cancelled(monkeypatch, _side_by_side)

    def send(real: Callable[..., Any], request: urllib.request.Request) -> Any:
        if broken[0] and request.full_url.split("?")[0].endswith(refused):
            raise refusal(403)
        cancelled.wait(10)
        return real(request)

    puts = on_put(monkeypatch, send)

    with pytest.raises(StoreError, match="403"):
        deliver(control, tier, store)

    assert (control / "proposal.json").exists()
    assert not api.snapshot_posts
    assert len(puts) <= 9
    held = set(api.blobs)
    broken[0] = False
    puts.clear()

    deliver(control, tier, store)

    sent = sorted(r.full_url.split("?")[0].rsplit("/", 1)[-1] for r in puts)
    assert sent == sorted(set(digests) - held)
    assert not (control / "proposal.json").exists()


def test_deliver_tries_a_broken_send_again(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    propose_many(workdir, tier, tmp_path / "c", 1)

    def send(real: Callable[..., Any], request: urllib.request.Request) -> Any:
        if len(puts) == 1:
            raise urllib.error.URLError(ConnectionResetError())
        return real(request)

    puts = on_put(monkeypatch, send)

    deliver(tmp_path / "c", tier, store)

    assert len(puts) == 2
    assert api.published(sha(b"00"))


def test_deliver_logs_how_far_it_is(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    capsys: pytest.CaptureFixture[str],
) -> None:
    propose_many(workdir, tier, tmp_path / "c", 3)
    # A file the store already holds counts as sent.
    api.blobs[sha(b"01")] = b"01"

    deliver(tmp_path / "c", tier, store)

    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if "sent" in line] == [
        f"deliver: sent {done}/3" for done in range(4)
    ]


def test_two_large_files_sent_together_both_arrive(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    large = [b"0123456789abcdefghij", b"abcdefghij0123456789"]
    for i, data in enumerate(large):
        put(workdir, f"big{i}.bin", data)
    propose(workdir, tier, tmp_path / "c", run_id="r1", project_id=PROJECT)

    deliver(tmp_path / "c", tier, store)

    assert [api.blob_bytes(sha(data)) for data in large] == large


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
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    clock: FakeClock,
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


def test_an_existing_mirror_file_is_adopted_into_the_tier(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    seed(tmp_path, store)
    put(workdir, "a.txt", b"alpha")

    materialise_site(workdir, tier, store)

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
