"""`RsyncTransfer` against the fake cluster, moving real files with the local rsync."""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
from base64 import urlsafe_b64encode
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

import pytest

from runner import (
    DeliveryHeld,
    DeliveryLost,
    Fetched,
    FolderSend,
    FolderSendError,
    JobCreate,
    RsyncTransfer,
    Site,
    TransportError,
    apply_one,
    retire,
)
from runner._mirror import list_mirror, present_files
from runner._transports.ssh import SshSession, SshTarget
from tests.support.slurm_shim import cut_rsync

if TYPE_CHECKING:
    from collections.abc import Sequence

JOB = "job-1"
BIG = 4 * 1024 * 1024
OLD_NS = 946684800 * 10**9
LINKED_NS = 1_700_000_000_123_456_000
PARTIAL = ".pypsa-app-partial"

if shutil.which("rsync") is None:
    pytest.skip("rsync is not installed", allow_module_level=True)

_OPENRSYNC = (
    "openrsync"
    in subprocess.run(
        ["rsync", "--version"], capture_output=True, text=True, check=False
    ).stdout
)


def write(root: Path, path: str, data: str | bytes) -> Path:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data.encode() if isinstance(data, str) else data)
    return file


class Cluster:
    """A project folder, its mirror on the fake cluster and the transfer between."""

    def __init__(self, tmp_path: Path, shim_dir: Path) -> None:
        self.workdir = tmp_path / "my project"
        self.workdir.mkdir()
        # A space, as the remote paths reach a shell.
        self.root = tmp_path / "remote root"
        self.mirror = self.root / "mirror"
        self.mirror.mkdir(parents=True)
        self.tier = tmp_path / "tier"
        self.shim_dir = shim_dir
        self.cut = tmp_path / "cut"
        self.session = SshSession(
            SshTarget(name="cluster", host="cluster", user="u"), tmp_path / "ssh"
        )
        self.site = Site(self.session, str(self.mirror), str(self.root))
        self.listed: list[tuple[str, set[str]]] = []
        self.before_rsync = []
        self.transfer = RsyncTransfer(
            tier=self.tier,
            commit=self._commit,
        )
        real = self.session.rsync

        async def rsync(args: Sequence[str], **kwargs: object) -> object:
            for arg in args:
                if arg.startswith("--files-from="):
                    names = Path(arg.partition("=")[2]).read_bytes().split(b"\0")
                    flags = args[0]
                    listed = {n.decode().removeprefix("/") for n in names if n}
                    self.listed.append((flags, listed))
            if self.before_rsync:
                self.before_rsync.pop(0)()
            return await real(args, **kwargs)

        self.session.rsync = rsync

    async def _commit(self, _job_id: str) -> str:
        return "c" * 40

    async def send(self, job_id: str = JOB, **folder: list[str]) -> None:
        spec = JobCreate(workdir_path=str(self.workdir), folder=FolderSend(**folder))
        await self.transfer.send(self.site, job_id, spec)

    async def collect(self, job_id: str = JOB) -> Fetched:
        return await self.transfer.collect(self.site, job_id, str(self.workdir))

    async def bring_home(self, job_id: str = JOB) -> None:
        """Put what the run wrote into the folder, as the setup of a later send."""
        fetched = await self.collect(job_id)
        for path, item in fetched.items.items():
            staged = fetched.staging / path if item.kind == "file" else None
            apply_one(self.workdir, staged, item, fetched.sent.items.get(path))

    def run_dir(self, job_id: str = JOB) -> Path:
        return self.workdir / ".pypsa-app" / "runs" / job_id

    def cut_rsync(self, after: int) -> None:
        """Drop every rsync connection after `after` bytes, until `mend`."""
        cut_rsync(self.shim_dir, self.cut, after)

    def mend(self) -> None:
        self.cut.unlink()

    def ssh_calls(self) -> int:
        log = self.shim_dir / "calls.log"
        return len(log.read_text().splitlines()) if log.exists() else 0


@pytest.fixture
def cluster(tmp_path: Path, shim_dir: Path) -> Cluster:
    return Cluster(tmp_path, shim_dir)


def listed(cluster: Cluster) -> set[str]:
    return set().union(*(names for _, names in cluster.listed))


async def test_a_second_send_lists_the_changed_file_and_nothing_else(
    cluster: Cluster,
) -> None:
    write(cluster.workdir, "a.txt", "one")
    write(cluster.workdir, "data/b c.txt", "two")
    write(cluster.workdir, "runs/kept.txt", "kept")
    await cluster.send()
    assert listed(cluster) == {"a.txt", "data/b c.txt", "runs/kept.txt"}
    assert (cluster.mirror / "data/b c.txt").read_text() == "two"

    cluster.listed.clear()
    write(cluster.workdir, "a.txt", "uno")
    await cluster.send("job-2")

    assert listed(cluster) == {"a.txt"}
    assert (cluster.mirror / "a.txt").read_text() == "uno"


async def test_two_clusters_with_one_root_keep_their_own_state(
    cluster: Cluster,
) -> None:
    write(cluster.workdir, "a.txt", "a")
    await cluster.send()
    first = cluster.session.target
    cluster.session.target = dataclasses.replace(first, host="other")
    aside = cluster.mirror.rename(cluster.root / "aside")
    cluster.mirror.mkdir()
    await cluster.send("job-2")
    cluster.session.target = first
    shutil.rmtree(cluster.mirror)
    aside.rename(cluster.mirror)
    cluster.listed.clear()

    await cluster.send("job-3")

    assert listed(cluster) == set()


async def test_send_removes_what_was_deleted_and_keeps_what_the_cluster_owns(
    cluster: Cluster,
) -> None:
    write(cluster.workdir, "old/deep/gone.txt", "x")
    write(cluster.workdir, "stays.txt", "x")
    await cluster.send()
    write(cluster.mirror, "results/big.nc", "r")
    write(cluster.mirror, ".snakemake/metadata/m", "m")
    shutil.rmtree(cluster.workdir / "old")

    await cluster.send("job-2", retrieved=["results"])

    assert not (cluster.mirror / "old").exists()
    assert (cluster.mirror / "stays.txt").exists()
    assert (cluster.mirror / "results/big.nc").exists()
    assert (cluster.mirror / ".snakemake/metadata/m").exists()


async def test_a_runs_config_is_sent_past_the_exclude_patterns(
    cluster: Cluster,
) -> None:
    config = f"runs/{UUID(int=1)}/config.yaml"
    write(cluster.workdir, config, "a: 1")
    write(cluster.workdir, "runs/mine.txt", "mine")

    await cluster.send(exclude=["/runs/"])

    assert listed(cluster) == {config}


async def test_an_empty_folder_reaches_the_cluster(cluster: Cluster) -> None:
    (cluster.workdir / "-out/deep").mkdir(parents=True)

    await cluster.send()

    assert (cluster.mirror / "-out/deep").is_dir()


async def test_store_links_arrive_as_files_and_in_tree_links_stay_links(
    cluster: Cluster,
) -> None:
    digest = "ab" + "0" * 62
    blob = write(cluster.tier, f"objects/ab/{digest}", "from the tier")
    write(cluster.workdir, "a.txt", "a")
    (cluster.workdir / "data").mkdir()
    (cluster.workdir / "data/stored.txt").symlink_to(blob)
    (cluster.workdir / "data/rel.lnk").symlink_to("../a.txt")
    (cluster.workdir / "data/abs.lnk").symlink_to(cluster.workdir / "a.txt")

    await cluster.send()

    stored = cluster.mirror / "data/stored.txt"
    assert not stored.is_symlink()
    assert stored.read_text() == "from the tier"
    for name in ("rel.lnk", "abs.lnk"):
        assert str((cluster.mirror / "data" / name).readlink()) == "../a.txt"


def mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def stored(store: Path, data: str) -> Path:
    """Put `data` in the object store below `store`, read-only as a store keeps it."""
    blob = write(store, "objects/ab/" + "ab" + "0" * 62, data)
    blob.chmod(0o444)
    os.utime(blob, ns=(OLD_NS, OLD_NS))
    return blob


def mtime_ns(path: Path) -> int:
    return path.stat(follow_symlinks=False).st_mtime_ns


async def test_a_cached_output_comes_home_writable(cluster: Cluster) -> None:
    await cluster.send()
    blob = stored(cluster.root / ".cache", "cached")
    link = cluster.mirror / "out.txt"
    link.symlink_to(blob)
    os.utime(link, ns=(LINKED_NS, LINKED_NS), follow_symlinks=False)
    write(cluster.mirror, "protected.txt", "mine").chmod(0o444)

    fetched = await cluster.collect()

    assert not (fetched.staging / "out.txt").is_symlink()
    assert fetched.items["out.txt"].mode & 0o200
    assert fetched.items["protected.txt"].mode == 0o444
    assert mode(blob) == 0o444
    # The time of the link, as the object's is older than the output's inputs.
    assert fetched.items["out.txt"].mtime_ns == LINKED_NS

    await cluster.bring_home()
    cluster.listed.clear()
    await cluster.send("job-2")
    assert listed(cluster) == set()


async def test_a_local_store_link_arrives_writable(cluster: Cluster) -> None:
    blob = stored(cluster.tier, "from the tier")
    link = cluster.workdir / "out.txt"
    link.symlink_to(blob)
    os.utime(link, ns=(LINKED_NS, LINKED_NS), follow_symlinks=False)
    write(cluster.workdir, "-protected.txt", "mine").chmod(0o444)

    await cluster.send()

    assert mode(cluster.mirror / "out.txt") & 0o200
    assert mode(cluster.mirror / "-protected.txt") == 0o444
    assert mode(blob) == 0o444
    assert mtime_ns(cluster.mirror / "out.txt") == LINKED_NS

    cluster.listed.clear()
    await cluster.send("job-2")
    assert listed(cluster) == set()


async def test_a_cached_output_evicted_on_the_cluster_is_sent_again(
    cluster: Cluster,
) -> None:
    await cluster.send()
    blob = stored(cluster.root / ".cache", "cached")
    (cluster.mirror / "out.txt").symlink_to(blob)
    await cluster.bring_home()
    blob.unlink()

    await cluster.send("job-2")

    assert (cluster.mirror / "out.txt").read_text() == "cached"


async def test_links_by_the_physical_path_of_the_root_are_fetched(
    cluster: Cluster, tmp_path: Path
) -> None:
    alias = tmp_path / "home"
    alias.symlink_to(cluster.root)
    cluster.site = Site(cluster.session, str(alias / "mirror"), str(alias))
    await cluster.send()
    out = write(cluster.mirror, "results/out.csv", "out")
    (cluster.mirror / "latest.csv").symlink_to(out.resolve())
    blob = stored(cluster.root / ".cache", "cached")
    (cluster.mirror / "cached.csv").symlink_to(blob.resolve())

    fetched = await cluster.collect()

    assert fetched.outside == 0
    assert fetched.items["latest.csv"].target == "results/out.csv"
    assert (fetched.staging / "cached.csv").read_text() == "cached"


async def test_a_sent_link_keeps_its_time(cluster: Cluster) -> None:
    write(cluster.workdir, "raw/in.csv", "in")
    link = cluster.workdir / "in.csv"
    link.symlink_to("raw/in.csv")
    os.utime(link, ns=(LINKED_NS, LINKED_NS), follow_symlinks=False)

    await cluster.send()

    assert mtime_ns(cluster.mirror / "in.csv") == LINKED_NS


async def test_a_file_vanishing_during_the_send_triggers_another_round(
    cluster: Cluster,
) -> None:
    write(cluster.workdir, "a.txt", "a")
    write(cluster.workdir, "b.txt", "b")
    cluster.before_rsync.append((cluster.workdir / "a.txt").unlink)

    await cluster.send()

    assert len(cluster.listed) == 2
    assert not (cluster.mirror / "a.txt").exists()
    assert (cluster.mirror / "b.txt").read_text() == "b"


async def test_a_folder_that_keeps_changing_fails_the_send(cluster: Cluster) -> None:
    file = write(cluster.workdir, "a.txt", "a")
    cluster.before_rsync.extend(lambda n=n: file.write_text("a" * n) for n in (2, 3, 4))

    with pytest.raises(FolderSendError, match="kept changing"):
        await cluster.send()

    assert not (cluster.run_dir() / "sent.json").exists()


async def test_a_file_that_cannot_be_sent_is_named(cluster: Cluster) -> None:
    write(cluster.workdir, "a.txt", "a")
    # Kept on the cluster, so the file cannot take the folder's place.
    write(cluster.mirror, "a.txt/kept.txt", "kept")

    with pytest.raises(FolderSendError, match=r"could not be sent: [^$]*a\.txt") as err:
        await cluster.send(retrieved=["a.txt/kept.txt"])

    assert str(cluster.workdir) not in str(err.value)
    assert str(cluster.mirror) not in str(err.value)


async def test_a_failed_retry_leaves_no_record_of_the_attempt_before(
    cluster: Cluster,
) -> None:
    file = write(cluster.workdir, "a.txt", "a")
    await cluster.send()
    cluster.before_rsync.extend(lambda n=n: file.write_text("a" * n) for n in (3, 4, 5))
    file.write_text("aa")

    with pytest.raises(FolderSendError):
        await cluster.send()

    assert not (cluster.run_dir() / "sent.json").exists()


async def test_a_cut_connection_while_sending_resumes(cluster: Cluster) -> None:
    data = bytes(range(256)) * (BIG // 256)
    write(cluster.workdir, "data/big.bin", data)
    cluster.cut_rsync(BIG // 2)

    with pytest.raises(TransportError):
        await cluster.send()
    assert (cluster.mirror / "data" / PARTIAL / "big.bin").stat().st_size > 0
    cluster.mend()
    await cluster.send()

    assert (cluster.mirror / "data/big.bin").read_bytes() == data
    assert not list(cluster.mirror.rglob(PARTIAL))


async def test_a_partial_of_a_file_since_removed_does_not_stay(
    cluster: Cluster,
) -> None:
    write(cluster.workdir, "data/big.bin", bytes(BIG))
    cluster.cut_rsync(BIG // 2)
    with pytest.raises(TransportError):
        await cluster.send()
    cluster.mend()
    shutil.rmtree(cluster.workdir / "data")
    write(cluster.workdir, "data", "a file now")

    await cluster.send()

    assert (cluster.mirror / "data").read_text() == "a file now"


async def test_a_local_partial_folder_is_not_sent(cluster: Cluster) -> None:
    write(cluster.workdir, f"data/{PARTIAL}/big.bin", "half")

    await cluster.send()

    assert listed(cluster) == set()


async def test_names_rsync_reads_as_comments_are_sent(cluster: Cluster) -> None:
    write(cluster.workdir, "#a.txt", "a")
    write(cluster.workdir, ";b.txt", "b")

    await cluster.send()

    assert (cluster.mirror / "#a.txt").read_text() == "a"
    assert (cluster.mirror / ";b.txt").read_text() == "b"


@pytest.mark.skipif(
    _OPENRSYNC, reason="openrsync at both ends drops such a name, a cluster has GNU"
)
async def test_names_rsync_reads_as_comments_are_fetched(cluster: Cluster) -> None:
    await cluster.send()
    write(cluster.mirror, "#out.txt", "out")

    fetched = await cluster.collect()

    assert (fetched.staging / "#out.txt").read_text() == "out"


async def test_neither_direction_changes_the_mode_of_the_target_root(
    cluster: Cluster,
) -> None:
    cluster.workdir.chmod(0o755)
    cluster.mirror.chmod(0o700)
    write(cluster.workdir, "new/deep/in.txt", "in")

    await cluster.send()

    assert cluster.mirror.stat().st_mode & 0o777 == 0o700
    assert (cluster.mirror / "new/deep/in.txt").read_text() == "in"

    write(cluster.mirror, "results/deep/out.txt", "out")
    cluster.mirror.chmod(0o711)
    fetched = await cluster.collect()

    # The run's folder was made here, by no rsync.
    assert fetched.staging.stat().st_mode == cluster.run_dir().stat().st_mode
    assert (fetched.staging / "results/deep/out.txt").read_text() == "out"


async def test_deliver_brings_back_what_the_run_wrote(cluster: Cluster) -> None:
    write(cluster.workdir, "a.txt", "a")
    write(cluster.workdir, "keep.txt", "mine")
    await cluster.send(retrieved=["large"])
    write(cluster.mirror, "results/new file.csv", "new")
    write(cluster.mirror, "large/huge.nc", "huge")
    write(cluster.mirror, "a.txt", "changed")
    write(cluster.root, ".cache/objects/cd/cdef", "cached")
    (cluster.mirror / "results/cached.nc").symlink_to(
        cluster.root / ".cache/objects/cd/cdef"
    )
    (cluster.mirror / "results/rel.lnk").symlink_to("../a.txt")
    (cluster.mirror / "results/abs.lnk").symlink_to(cluster.mirror / "a.txt")
    (cluster.mirror / "results/outside.lnk").symlink_to("/etc/hosts")
    (cluster.mirror / "results/dangling.lnk").symlink_to(
        cluster.root / ".cache/objects/00/gone"
    )
    cluster.listed.clear()

    fetched = await cluster.collect()

    assert listed(cluster) == {"results/new file.csv", "results/cached.nc", "a.txt"}
    assert set(fetched.items) == {
        "results/new file.csv",
        "results/cached.nc",
        "results/rel.lnk",
        "results/abs.lnk",
        "a.txt",
    }
    results = fetched.staging / "results"
    assert (results / "new file.csv").read_text() == "new"
    assert not (results / "cached.nc").is_symlink()
    assert (results / "cached.nc").read_text() == "cached"
    assert fetched.items["results/rel.lnk"].target == "../a.txt"
    assert fetched.items["results/abs.lnk"].target == "../a.txt"
    assert (fetched.staging / "a.txt").read_text() == "changed"
    assert fetched.outside == 2
    assert (cluster.workdir / "a.txt").read_text() == "a"

    await cluster.bring_home()
    cluster.listed.clear()
    await cluster.send("job-2", retrieved=["large"])
    assert listed(cluster) == set()


async def test_a_marker_the_run_cleared_is_reported(cluster: Cluster) -> None:
    cleared = ".snakemake/incomplete/Y2xlYXJlZA=="
    rewritten = ".snakemake/incomplete/cmV3cml0dGVu"
    await cluster.send()
    # As a killed snakemake leaves them, and a later one clears them.
    for marker in (cleared, rewritten):
        write(cluster.mirror, marker, "{}")
    await cluster.bring_home()
    await cluster.send("job-2")
    for marker in (cleared, rewritten):
        (cluster.mirror / marker).unlink()
    write(cluster.mirror, "cleared", "whole")
    write(cluster.mirror, "rewritten", "whole")

    fetched = await cluster.collect("job-2")

    assert set(fetched.items) == {"cleared", "rewritten"}
    assert sorted(fetched.cleared) == [cleared, rewritten]
    (cluster.workdir / cleared).unlink()
    write(cluster.workdir, rewritten, "local")
    cluster.listed.clear()
    await cluster.send("job-3")
    assert listed(cluster) == {rewritten}


def marker_of(output: str) -> str:
    """Return where Snakemake marks `output` as unfinished."""
    name = urlsafe_b64encode(output.encode()).decode()
    # Snakemake splits a name longer than the file system takes.
    name = f"@{name[:254]}/{name[254:]}" if len(name) > 254 else name
    return f".snakemake/incomplete/{name}"


async def leave_unfinished(cluster: Cluster, output: str, file: str) -> str:
    """Bring home a killed run's partial `file` of `output`, and return its marker."""
    marker = marker_of(output)
    await cluster.send()
    write(cluster.mirror, marker, "{}")
    write(cluster.mirror, file, "partial")
    await cluster.bring_home()
    assert (cluster.workdir / file).read_text() == "partial"
    assert (cluster.workdir / marker).exists()
    return marker


@pytest.mark.parametrize(
    ("output", "file", "folders"),
    [
        ("x.nc", "x.nc", []),
        ("folder", "folder/deep/part", ["folder/deep", "folder"]),
        ("long/" + "x" * 200, "long/" + "x" * 200, []),
    ],
    ids=["file", "folder", "long"],
)
async def test_an_unfinished_output_gone_from_the_cluster_is_reported(
    cluster: Cluster, output: str, file: str, folders: list[str]
) -> None:
    write(cluster.workdir, "long/mine.txt", "mine")
    marker = await leave_unfinished(cluster, output, file)

    # As a finished `temp()` output and that of a failed rule both leave it.
    await cluster.send("job-2")
    (cluster.mirror / marker).unlink()
    (cluster.mirror / file).unlink()
    fetched = await cluster.collect("job-2")

    assert fetched.items == {}
    assert fetched.cleared == [file, *folders, marker]


async def test_the_unfinished_files_of_a_finished_folder_are_reported(
    cluster: Cluster,
) -> None:
    marker = await leave_unfinished(cluster, "folder", "folder/old")

    await cluster.send("job-2")
    (cluster.mirror / marker).unlink()
    (cluster.mirror / "folder/old").unlink()
    write(cluster.mirror, "folder/new", "whole")
    fetched = await cluster.collect("job-2")

    assert set(fetched.items) == {"folder/new"}
    assert fetched.cleared == ["folder/old", marker]


async def test_an_output_named_by_its_absolute_path_is_cleared(
    cluster: Cluster, tmp_path: Path
) -> None:
    alias = tmp_path / "home"
    alias.symlink_to(cluster.root)
    cluster.site = Site(cluster.session, str(alias / "mirror"), str(alias))
    output = str(cluster.mirror.resolve() / "x.nc")
    marker = await leave_unfinished(cluster, output, "x.nc")

    await cluster.send("job-2")
    (cluster.mirror / marker).unlink()
    (cluster.mirror / "x.nc").unlink()
    fetched = await cluster.collect("job-2")

    assert fetched.cleared == ["x.nc", marker]


async def test_an_output_finished_here_is_not_unfinished_on_the_cluster(
    cluster: Cluster,
) -> None:
    marker = await leave_unfinished(cluster, "x.nc", "x.nc")
    (cluster.workdir / marker).unlink()
    write(cluster.workdir, "x.nc", "whole")

    await cluster.send("job-2")

    assert (cluster.mirror / "x.nc").read_text() == "whole"
    assert not (cluster.mirror / marker).exists()


async def test_a_cut_connection_while_fetching_resumes(cluster: Cluster) -> None:
    await cluster.send()
    data = bytes(range(256)) * (BIG // 256)
    write(cluster.mirror, "a.txt", "small")
    write(cluster.mirror, "data/big.bin", data)
    cluster.cut_rsync(BIG // 2)

    with pytest.raises(DeliveryHeld) as held:
        await cluster.collect()
    assert held.value.note == "the cluster could not be reached"
    incoming = cluster.run_dir() / "incoming"
    assert (incoming / "data" / PARTIAL / "big.bin").stat().st_size > 0
    assert not (cluster.workdir / "data").exists()
    cluster.mend()

    fetched = await cluster.collect()
    assert (fetched.staging / "data/big.bin").read_bytes() == data
    assert not list(fetched.staging.rglob(PARTIAL))


async def test_a_fetch_that_fails_on_a_reachable_cluster_says_so(
    cluster: Cluster, caplog: pytest.LogCaptureFixture
) -> None:
    await cluster.send()
    write(cluster.mirror, "locked.txt", "x").chmod(0)

    with pytest.raises(DeliveryHeld) as held:
        await cluster.collect()

    assert held.value.note == "the run's files could not be fetched"
    assert JOB in caplog.text
    assert "locked.txt" in caplog.text


async def test_the_record_of_the_send_is_not_read_through_a_link(
    cluster: Cluster,
) -> None:
    await cluster.send()
    record = cluster.run_dir() / "sent.json"
    record.rename(cluster.root / "sent.json")
    record.symlink_to(cluster.root / "sent.json")

    with pytest.raises(DeliveryLost):
        await cluster.collect()


async def test_collect_without_the_remote_root_is_held(cluster: Cluster) -> None:
    await cluster.send()
    shutil.rmtree(cluster.root)

    with pytest.raises(DeliveryHeld) as held:
        await cluster.collect()

    assert held.value.note == "the cluster's storage could not be reached"


async def test_a_second_collect_after_the_fetch_makes_no_ssh_call(
    cluster: Cluster,
) -> None:
    await cluster.send()
    write(cluster.mirror, "out.txt", "out")
    first = await cluster.collect()
    calls = cluster.ssh_calls()

    assert await cluster.collect() == first

    assert cluster.ssh_calls() == calls


async def test_collect_does_not_create_a_missing_folder(cluster: Cluster) -> None:
    await cluster.send()
    shutil.rmtree(cluster.workdir)

    with pytest.raises(DeliveryLost):
        await cluster.collect()

    assert not cluster.workdir.exists()


async def test_collect_without_the_record_of_the_send_is_lost(
    cluster: Cluster,
) -> None:
    with pytest.raises(DeliveryLost) as lost:
        await cluster.collect()

    assert lost.value.note == (
        "the record of what was sent is gone, so no file was applied"
    )


async def test_collect_without_the_mirror_is_lost(cluster: Cluster) -> None:
    await cluster.send()
    shutil.rmtree(cluster.mirror)

    with pytest.raises(DeliveryLost) as lost:
        await cluster.collect()

    assert lost.value.note == "the run's copy on the cluster is gone"


async def test_an_unreachable_cluster_is_held_not_lost(cluster: Cluster) -> None:
    await cluster.send()
    (cluster.shim_dir / "ssh").write_text("#!/bin/bash\nexit 255\n")

    with pytest.raises(DeliveryHeld, match="could not be reached"):
        await cluster.collect()


async def test_retire_removes_what_the_transfer_left(cluster: Cluster) -> None:
    await cluster.send()
    write(cluster.mirror, "out.txt", "out")
    await cluster.collect()
    write(cluster.run_dir(), "delivery.json", "{}")

    retire(cluster.workdir, JOB)

    # The journal is the backend's to remove.
    assert [p.name for p in cluster.run_dir().iterdir()] == ["delivery.json"]


async def test_retire_removes_a_read_only_staged_folder(cluster: Cluster) -> None:
    await cluster.send()
    write(cluster.mirror, "results/maps/out.txt", "out")
    await cluster.collect()
    # As GNU rsync leaves it for a folder the run protected.
    (cluster.run_dir() / "incoming/results/maps").chmod(0o555)

    retire(cluster.workdir, JOB)

    assert not cluster.run_dir().exists()


async def test_retire_leaves_a_missing_folder_missing(tmp_path: Path) -> None:
    retire(tmp_path / "gone", JOB)

    assert not (tmp_path / "gone").exists()


async def test_a_send_clears_its_own_records_and_no_others(cluster: Cluster) -> None:
    await cluster.send("other")
    await cluster.send()
    await cluster.collect()

    await cluster.send()

    assert [p.name for p in cluster.run_dir().iterdir()] == ["sent.json"]
    assert (cluster.run_dir("other") / "sent.json").exists()


async def test_a_mode_change_alone_is_sent(cluster: Cluster) -> None:
    script = write(cluster.workdir, "run.sh", "#!/bin/sh")
    script.chmod(0o644)
    write(cluster.workdir, "same.txt", "same")
    await cluster.send()
    cluster.listed.clear()
    script.chmod(0o755)

    await cluster.send("job-2")

    assert listed(cluster) == {"run.sh"}
    assert mode(cluster.mirror / "run.sh") == 0o755


async def test_a_round_after_an_edit_sends_only_the_edit(cluster: Cluster) -> None:
    write(cluster.workdir, "big.bin", "big")
    note = write(cluster.workdir, "note.txt", "one")
    cluster.before_rsync.append(lambda: note.write_text("edited"))

    await cluster.send()

    assert [names for _, names in cluster.listed] == [
        {"big.bin", "note.txt"},
        {"note.txt"},
    ]
    assert (cluster.mirror / "note.txt").read_text() == "edited"


async def test_a_mirror_listing_over_16_mib_is_read(cluster: Cluster) -> None:
    # In place of the `find`, 5,000 records of 4,000 character names, 20 MB.
    listing = (
        """perl -e 'for (1..5000) { print join("\\0", "x" x 4000 . $_, """
        """qw(f 1 0 0 1 - f)), "\\0" }'"""
    )
    real = cluster.session.run

    async def run(_command: str, **kwargs: object) -> object:
        return await real(listing, **kwargs)

    cluster.session.run = run

    entries = await list_mirror(cluster.site)

    assert entries is not None
    assert len(entries) == 5000


async def test_present_files_over_16_mib_are_all_reported(cluster: Cluster) -> None:
    name = "x" * 200
    write(cluster.mirror, name, "")

    present = await present_files(cluster.site, [name] * 100_000)

    assert present == [name] * 100_000
