"""The slurm-ssh transport's SSH courier over the fake login node, rsync run for real."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tempfile
from typing import TYPE_CHECKING, Any

import pytest

from runner import control
from runner.errors import TransportError
from runner.models import JobCreate, SiteStore
from runner.transports.slurm_ssh import PulledProposal, SiteProbe
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl
from tests.support.site_tier import stock

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


def _row(path: str, digest: str, size: int = 1) -> dict[str, Any]:
    return {"path": path, "hash": digest, "size": size, "mtime_ns": None, "mode": None}


def _tier_files(tier: Path) -> set[str]:
    return {p.name for p in (tier / "objects").rglob("*") if p.is_file()}


class Rig:
    """A hub tier, a cluster tier and a transport wired to both."""

    def __init__(
        self, make: Callable[..., SlurmSshTransport], tmp: Path, remote: Path
    ) -> None:
        self.hub = tmp / "hubtier"
        self.hub.mkdir()
        self.site = remote / ".cache"
        self.rows: bytes | None = None
        self.transport = make(
            hub_tier=self.hub,
            site_tier=str(self.site),
            current_rows=lambda _workdir: self.rows,
            roots=lambda _workdir: ("/resources",),
        )

    def set_rows(self, rows: list[dict[str, Any]], bundle: str | None = None) -> None:
        self.rows = json.dumps({"bundle_hash": bundle, "files": rows}).encode()


@pytest.fixture
def rig(
    make_transport: Callable[..., SlurmSshTransport], tmp_path: Path, remote_root: Path
) -> Rig:
    return Rig(make_transport, tmp_path, remote_root)


def _ssh_spec(workdir: Path) -> JobCreate:
    return JobCreate(
        workdir_path=str(workdir),
        site_store=SiteStore(project_id="p", courier="ssh"),
    )


async def _ctl(rig: Rig, workdir: Path) -> Path:
    return _rctl(await rig.transport.mirror(str(workdir)))


def _rsyncs(shim_dir: Path) -> int:
    lines = (shim_dir / "calls.log").read_text().splitlines()
    return sum(line.startswith("ssh rsync --server") for line in lines)


async def test_ssh_stage_writes_the_rows_and_pushes_the_missing_hub_objects(
    rig: Rig, workdir: Path
) -> None:
    a, b = (
        stock(rig.hub, b"alpha", read_only=True),
        stock(rig.hub, b"beta", read_only=True),
    )
    bundle = stock(rig.hub, b"bundle", read_only=True)
    dangling = "f" * 64
    rig.set_rows([_row("a.txt", a), _row("b.txt", b), _row("c.txt", dangling)], bundle)

    await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))

    ctl = await _ctl(rig, workdir)
    assert (ctl / control.SNAPSHOT_ROWS_FILE).read_bytes() == rig.rows
    assert _tier_files(rig.site) == {a, b, bundle}
    assert not (rig.site / "objects" / dangling[:2] / dangling).exists()


async def test_a_second_ssh_stage_pushes_nothing(
    rig: Rig, workdir: Path, shim_dir: Path
) -> None:
    rig.set_rows([_row("a.txt", stock(rig.hub, b"alpha", read_only=True))])
    await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))
    assert _rsyncs(shim_dir) == 1

    def identities() -> dict[Path, tuple[int, int]]:
        return {
            p: (p.stat().st_ino, p.stat().st_mtime_ns)
            for p in rig.site.rglob("*")
            if p.is_file()
        }

    objects = identities()

    await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))

    assert identities() == objects


async def test_ssh_stage_without_rows_refuses_before_launch(
    rig: Rig, workdir: Path
) -> None:
    with pytest.raises(TransportError):
        await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))

    assert not (await _ctl(rig, workdir) / control.SNAPSHOT_ROWS_FILE).exists()
    assert not rig.site.exists()


async def test_a_tilde_site_tier_is_not_created_literally(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    hub = tmp_path / "hubtier"
    hub.mkdir()
    held = stock(hub, b"held", read_only=True)
    rows = json.dumps({"bundle_hash": None, "files": [_row("a", held)]}).encode()
    transport = make_transport(
        hub_tier=hub,
        site_tier="~/pa/.cache",
        current_rows=lambda _workdir: rows,
        roots=lambda _workdir: ("/resources",),
    )

    await transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))

    assert list(tmp_path.rglob("~")) == []
    assert _tier_files(home / "pa" / ".cache") == {held}
    assert await transport.fetch_object(held) is True
    assert await transport.fetch_object("a" * 64) is False


async def test_bucket_stage_pushes_nothing(rig: Rig, workdir: Path) -> None:
    rig.set_rows([_row("a.txt", stock(rig.hub, b"alpha", read_only=True))])
    spec = JobCreate(workdir_path=str(workdir), site_store=SiteStore(project_id="p"))

    await rig.transport.stage(JOB_ID, str(workdir), spec)

    assert not rig.site.exists()
    assert not (await _ctl(rig, workdir) / control.SNAPSHOT_ROWS_FILE).exists()


async def _proposal(rig: Rig, workdir: Path, blobs: dict[str, bytes]) -> dict[str, Any]:
    """A proposal on the cluster whose blobs sit in the cluster tier."""
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True, exist_ok=True)
    held = {path: stock(rig.site, data, read_only=True) for path, data in blobs.items()}
    bundle = stock(rig.site, b"new bundle", read_only=True)
    document = {
        "project_id": "p",
        "bundle_hash": bundle,
        "files": [
            _row(path, digest, len(blobs[path])) for path, digest in held.items()
        ],
        "blobs": [
            *({"hash": h, "size": len(blobs[p])} for p, h in held.items()),
            {"hash": bundle, "size": 10},
        ],
    }
    (ctl / control.PROPOSAL_FILE).write_text(json.dumps(document))
    return document


async def test_deliver_proposal_pulls_non_retrieved_blobs_and_reports_the_rest(
    rig: Rig, workdir: Path
) -> None:
    document = await _proposal(
        rig, workdir, {"results/out.txt": b"out", "resources/big.nc": b"big"}
    )
    out = hashlib.sha256(b"out").hexdigest()
    big = hashlib.sha256(b"big").hexdigest()

    pulled = await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    assert isinstance(pulled, PulledProposal)
    assert pulled.document == document
    assert pulled.site_held == {big: 3}
    assert _tier_files(rig.hub) == {out, document["bundle_hash"]}


async def test_a_retrieved_row_already_in_the_base_is_still_site_held(
    rig: Rig, workdir: Path
) -> None:
    document = await _proposal(rig, workdir, {"results/out.txt": b"out"})
    old = stock(rig.site, b"old", read_only=True)
    document["files"].append(_row("resources/old.nc", old, 3))
    ctl = await _ctl(rig, workdir)
    (ctl / control.PROPOSAL_FILE).write_text(json.dumps(document))

    pulled = await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    assert isinstance(pulled, PulledProposal)
    assert pulled.site_held == {old: 3}


async def test_an_unreachable_host_raises_a_transport_error(
    rig: Rig, workdir: Path, shim_dir: Path
) -> None:
    (shim_dir / "ssh").write_text("#!/bin/bash\necho refused >&2\nexit 255\n")

    with pytest.raises(TransportError):
        await rig.transport.deliver_proposal(JOB_ID, str(workdir))
    with pytest.raises(TransportError):
        await rig.transport.fetch_object("a" * 64)


async def test_no_proposal_is_none(rig: Rig, workdir: Path) -> None:
    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "none"


async def test_a_bucketless_run_staged_without_the_marker_is_unstaged(
    rig: Rig, workdir: Path
) -> None:
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True)

    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "unstaged"

    (ctl / control.SNAPSHOT_ROWS_FILE).write_text("{}")
    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "none"


async def test_a_job_cancelled_before_it_proposed_proposes_on_delivery(
    rig: Rig, workdir: Path
) -> None:
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True)
    (ctl / control.SNAPSHOT_ROWS_FILE).write_text("{}")
    document = await _proposal(rig, workdir, {"results/out.txt": b"out"})
    proposal = (ctl / control.PROPOSAL_FILE).read_text()
    (ctl / control.PROPOSAL_FILE).unlink()
    (ctl / control.PROPOSAL_SCRIPT).write_text(
        f"#!/bin/bash\ncat > {ctl / control.PROPOSAL_FILE} <<'EOF'\n{proposal}\nEOF\n"
    )

    pulled = await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    assert isinstance(pulled, PulledProposal)
    assert pulled.document == document


@pytest.mark.parametrize("reason", [True, False])
async def test_a_job_whose_inline_propose_failed_is_not_proposed_again(
    rig: Rig, workdir: Path, *, reason: bool
) -> None:
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True)
    (ctl / control.SNAPSHOT_ROWS_FILE).write_text("{}")
    (ctl / control.PROPOSAL_SCRIPT).write_text("#!/bin/bash\nexit 1\n")
    (ctl / control.PROPOSE_ATTEMPTED_FILE).write_text("")
    if reason:
        (ctl / control.REASON_FILE).write_text("proposing the outputs failed\n")

    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "none"


async def test_an_object_the_cluster_no_longer_holds_makes_the_proposal_lost(
    rig: Rig, workdir: Path
) -> None:
    document = await _proposal(rig, workdir, {"results/out.txt": b"out"})
    gone = hashlib.sha256(b"out").hexdigest()
    (rig.site / "objects" / gone[:2] / gone).unlink()
    ctl = await _ctl(rig, workdir)
    (ctl / control.SNAPSHOT_ROWS_FILE).write_text("{}")

    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "lost"

    assert not (ctl / control.PROPOSAL_FILE).exists()
    assert json.loads((ctl / f"{control.PROPOSAL_FILE}.lost").read_text()) == document
    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "none"


async def test_a_pull_that_fails_over_an_outage_stays_pending(
    rig: Rig, workdir: Path, shim_dir: Path
) -> None:
    await _proposal(rig, workdir, {"results/out.txt": b"out"})
    rsync = shim_dir / "rsync"
    rsync.write_text("#!/bin/bash\necho 'connection lost' >&2\nexit 12\n")
    rsync.chmod(0o755)

    with pytest.raises(TransportError):
        await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    ctl = await _ctl(rig, workdir)
    assert (ctl / control.PROPOSAL_FILE).exists()


async def test_delivered_json_reads_as_delivered(rig: Rig, workdir: Path) -> None:
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True)
    (ctl / control.DELIVERED_FILE).write_text("{}")

    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "delivered"


async def test_mark_delivered_makes_the_next_call_delivered(
    rig: Rig, workdir: Path
) -> None:
    document = await _proposal(rig, workdir, {"results/out.txt": b"out"})

    await rig.transport.mark_delivered(JOB_ID, str(workdir), document)

    ctl = await _ctl(rig, workdir)
    assert not (ctl / control.PROPOSAL_FILE).exists()
    assert (ctl / control.DELIVERED_FILE).exists()
    assert await rig.transport.deliver_proposal(JOB_ID, str(workdir)) == "delivered"


async def test_fetch_object_places_a_held_object_and_refuses_an_unknown_one(
    rig: Rig,
) -> None:
    held = stock(rig.site, b"held", read_only=True)

    assert await rig.transport.fetch_object(held) is True
    assert (rig.hub / "objects" / held[:2] / held).read_bytes() == b"held"
    assert await rig.transport.fetch_object("a" * 64) is False
    assert [p.name for p in (rig.hub / "objects").iterdir()] == [held[:2]]


async def test_fetch_object_raises_when_the_cluster_has_it_but_the_copy_fails(
    rig: Rig, shim_dir: Path
) -> None:
    held = stock(rig.site, b"held", read_only=True)
    rsync = shim_dir / "rsync"
    rsync.write_text("#!/bin/bash\necho 'Permission denied' >&2\nexit 23\n")
    rsync.chmod(0o755)

    with pytest.raises(TransportError):
        await rig.transport.fetch_object(held)
    assert await rig.transport.fetch_object("a" * 64) is False


@pytest.mark.parametrize(
    "bad", ["a" * 64 + "\nobjects/zz/other", "ab/../../../x", "A" * 64, "abc"]
)
async def test_a_malformed_hash_in_the_proposal_is_rejected_before_any_transfer(
    rig: Rig, workdir: Path, bad: str
) -> None:
    document = await _proposal(rig, workdir, {"results/out.txt": b"out"})
    document["files"].append(_row("results/evil.txt", bad))
    document["blobs"].append({"hash": bad, "size": 1})
    ctl = await _ctl(rig, workdir)
    (ctl / control.PROPOSAL_FILE).write_text(json.dumps(document))

    with pytest.raises(TransportError):
        await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    assert not (rig.hub / "objects").exists()


async def test_a_malformed_hash_in_a_proposal_blob_is_rejected(
    rig: Rig, workdir: Path
) -> None:
    document = await _proposal(rig, workdir, {"results/out.txt": b"out"})
    document["blobs"].append({"hash": "../x", "size": 1})
    ctl = await _ctl(rig, workdir)
    (ctl / control.PROPOSAL_FILE).write_text(json.dumps(document))

    with pytest.raises(TransportError):
        await rig.transport.deliver_proposal(JOB_ID, str(workdir))


async def test_fetch_object_rejects_a_malformed_digest(rig: Rig) -> None:
    with pytest.raises(TransportError):
        await rig.transport.fetch_object("../../etc/passwd")


async def test_stage_rejects_a_malformed_hash_in_the_rows(
    rig: Rig, workdir: Path
) -> None:
    rig.set_rows([_row("a.txt", "ab/../../x")])

    with pytest.raises(TransportError):
        await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))


def _plant(tier: Path, digest: str, data: bytes) -> None:
    """Bytes at `digest`'s tier path that need not hash to it."""
    path = tier / "objects" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


async def test_fetch_object_refuses_bytes_that_do_not_hash_to_the_digest(
    rig: Rig,
) -> None:
    good = hashlib.sha256(b"good").hexdigest()
    _plant(rig.site, good, b"evil")

    assert await rig.transport.fetch_object(good) is False

    assert not (rig.hub / "objects" / good[:2] / good).exists()


async def test_fetch_object_installs_verified_bytes_and_leaves_no_staging(
    rig: Rig,
) -> None:
    digest = stock(rig.site, b"good", read_only=True)

    assert await rig.transport.fetch_object(digest) is True

    assert (rig.hub / "objects" / digest[:2] / digest).read_bytes() == b"good"
    assert [p.name for p in rig.hub.iterdir()] == ["objects"]


async def test_fetch_object_refuses_a_symlinked_site_object(
    rig: Rig, tmp_path: Path
) -> None:
    secret = tmp_path / "hub-secret"
    secret.write_bytes(b"hub only")
    digest = hashlib.sha256(b"hub only").hexdigest()
    link = rig.site / "objects" / digest[:2] / digest
    link.parent.mkdir(parents=True)
    link.symlink_to(secret)

    assert await rig.transport.fetch_object(digest) is False

    assert not (rig.hub / "objects" / digest[:2] / digest).exists()


async def test_pulled_proposal_refuses_same_size_wrong_bytes(
    rig: Rig, workdir: Path
) -> None:
    good = hashlib.sha256(b"good").hexdigest()
    _plant(rig.site, good, b"evil")
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True, exist_ok=True)
    document = {
        "project_id": "p",
        "bundle_hash": None,
        "files": [_row("results/a", good, 4)],
        "blobs": [{"hash": good, "size": 4}],
    }
    (ctl / control.PROPOSAL_FILE).write_text(json.dumps(document))

    with pytest.raises(TransportError):
        await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    assert not (rig.hub / "objects" / good[:2] / good).exists()


async def test_a_required_output_already_in_the_base_reaches_the_hub(
    rig: Rig, workdir: Path
) -> None:
    data = b"cutout"
    digest = stock(rig.site, data, read_only=True)
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True, exist_ok=True)
    # The base holds the hash under resources/, so site.propose omits it from
    # blobs; results/a is not retrieved and still needs it on the hub.
    document = {
        "project_id": "p",
        "bundle_hash": None,
        "files": [
            _row("resources/a", digest, len(data)),
            _row("results/a", digest, len(data)),
        ],
        "blobs": [],
    }
    (ctl / control.PROPOSAL_FILE).write_text(json.dumps(document))

    pulled = await rig.transport.deliver_proposal(JOB_ID, str(workdir))

    assert isinstance(pulled, PulledProposal)
    assert _tier_files(rig.hub) == {digest}
    assert pulled.site_held == {}


async def test_an_unsearchable_object_dir_is_not_a_miss(
    rig: Rig, shim_dir: Path
) -> None:
    held = stock(rig.site, b"held", read_only=True)
    rsync = shim_dir / "rsync"
    rsync.write_text("#!/bin/bash\necho 'Permission denied' >&2\nexit 23\n")
    rsync.chmod(0o755)
    parent = rig.site / "objects" / held[:2]
    parent.chmod(0o000)
    try:
        assert await rig.transport.probe_site_object(held) is SiteProbe.UNKNOWN
        with pytest.raises(TransportError):
            await rig.transport.fetch_object(held)
    finally:
        parent.chmod(0o755)
    assert await rig.transport.probe_site_object(held) is SiteProbe.PRESENT
    assert await rig.transport.probe_site_object("a" * 64) is SiteProbe.ABSENT


async def test_cancelling_a_pull_leaves_no_list_file_or_staging_dir(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = stock(rig.site, b"held", read_only=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = set(tmp_path.iterdir())

    running = asyncio.Event()

    async def hang(*_args: object, **_kwargs: object) -> None:
        running.set()
        await asyncio.Event().wait()

    rig.transport.session.rsync = hang  # type: ignore[method-assign]
    task = asyncio.create_task(rig.transport.fetch_object(held))
    await asyncio.wait_for(running.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert list(scratch.iterdir()) == []
    assert set(tmp_path.iterdir()) == before
    assert not list(rig.hub.parent.glob(".pypsa-app-staging-*"))
