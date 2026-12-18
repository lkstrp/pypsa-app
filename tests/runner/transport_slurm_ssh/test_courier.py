"""The slurm-ssh transport's SSH courier over the fake login node, rsync run for real."""

from __future__ import annotations

import hashlib
import json
import shutil
from typing import TYPE_CHECKING, Any

import pytest

from runner import _control as control
from runner._errors import TransportError
from runner._models import JobCreate, SiteStore
from runner._transports.slurm_ssh import PulledProposal
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner._transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


def _put(tier: Path, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = tier / "objects" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o444)
    return digest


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
    a, b = _put(rig.hub, b"alpha"), _put(rig.hub, b"beta")
    bundle = _put(rig.hub, b"bundle")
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
    rig.set_rows([_row("a.txt", _put(rig.hub, b"alpha"))])
    await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))
    assert _rsyncs(shim_dir) == 1
    objects = {p: p.stat().st_mtime_ns for p in rig.site.rglob("*") if p.is_file()}

    await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))

    assert {p: p.stat().st_mtime_ns for p in objects} == objects


async def test_ssh_stage_without_a_version_pushes_no_objects(
    rig: Rig, workdir: Path
) -> None:
    await rig.transport.stage(JOB_ID, str(workdir), _ssh_spec(workdir))

    assert not (await _ctl(rig, workdir) / control.SNAPSHOT_ROWS_FILE).exists()
    assert not rig.site.exists()


async def test_bucket_stage_pushes_nothing(rig: Rig, workdir: Path) -> None:
    rig.set_rows([_row("a.txt", _put(rig.hub, b"alpha"))])
    spec = JobCreate(workdir_path=str(workdir), site_store=SiteStore(project_id="p"))

    await rig.transport.stage(JOB_ID, str(workdir), spec)

    assert not rig.site.exists()
    assert not (await _ctl(rig, workdir) / control.SNAPSHOT_ROWS_FILE).exists()


async def _proposal(rig: Rig, workdir: Path, blobs: dict[str, bytes]) -> dict[str, Any]:
    """A proposal on the cluster whose blobs sit in the cluster tier."""
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True, exist_ok=True)
    held = {path: _put(rig.site, data) for path, data in blobs.items()}
    bundle = _put(rig.site, b"new bundle")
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
    old = _put(rig.site, b"old")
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
    held = _put(rig.site, b"held")

    assert await rig.transport.fetch_object(held) is True
    assert (rig.hub / "objects" / held[:2] / held).read_bytes() == b"held"
    assert await rig.transport.fetch_object("a" * 64) is False
    assert [p.name for p in (rig.hub / "objects").iterdir()] == [held[:2]]


async def test_fetch_object_raises_when_the_cluster_has_it_but_the_copy_fails(
    rig: Rig, shim_dir: Path
) -> None:
    held = _put(rig.site, b"held")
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


@pytest.mark.parametrize(
    "body",
    [
        '{"files": []}',
        "[]",
        '{"files":[{"hash":"x"}],"blobs":[]}',
        '{"files":[{"path":"a"}],"blobs":[]}',
    ],
)
async def test_a_malformed_proposal_is_rejected_before_any_transfer(
    rig: Rig, workdir: Path, body: str
) -> None:
    ctl = await _ctl(rig, workdir)
    ctl.mkdir(parents=True, exist_ok=True)
    (ctl / control.PROPOSAL_FILE).write_text(body)

    with pytest.raises(TransportError, match="malformed"):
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
    digest = _put(rig.site, b"good")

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
    digest = _put(rig.site, data)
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
