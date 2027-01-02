"""Shared network-record and upload/import helpers for network tests."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import pandas as pd
import pypsa
import pypsa.examples
import pytest
from sqlalchemy import select, update

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.models import NetworkSourceVerdict, Project, Run, User
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.networks.scan import list_networks
from pypsa_app.backend.services.networks.verdicts import set_verdict
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.conversion import convert_to_record
from pypsa_app.backend.workdir.networks import (
    conversion_staging_root,
    record_rel_for,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    ConversionStamp,
    network_name,
    read_stamp,
    write_network_record,
)
from pypsa_app.backend.workdir.tree import resolve_visible
from pypsa_app.backend.workdir.uploads import (
    finish_staged_upload,
    partial_upload_path,
    stage_upload,
)
from recordstats import RecordStatsError
from runner.contentstore import stream_digest
from tests.recordstats.networks import (
    dispatch_network,
    example_network,
    solved,
    with_weightings,
)
from tests.support.jobs import drain_jobs
from tests.support.shared import built_once
from tests.support.study import study_of, study_run
from tests.support.users import add_project
from tests.support.waiting import wait_for

# Re-exported so app tests keep importing the pypsa-only helpers from here.
__all__ = ["dispatch_network", "example_network", "solved", "with_weightings"]

if TYPE_CHECKING:
    import httpx
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session


def check_by_study(db: Session, project: Project, *paths: str) -> None:
    """Have a study run of `project` check `paths`, which converts them ahead."""
    study_run(db, study=study_of(db, project), verify=[("solved", p) for p in paths])


def listed_states(db: Session, project: Project) -> dict[str, str]:
    """The state of each listed network by path, read in a new transaction."""
    db.rollback()
    return {e.path: e.state for e in list_networks(db, project).data}


def add_available_network(
    db: Session, project: Project, rel: str, network: pypsa.Network | None = None
) -> str:
    """A network file at ``rel`` nobody asked for, its head checked.

    Returns the record path it lists under.
    """
    dest = project_dir(project) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    (network or tiny(Path(rel).stem)).export_to_netcdf(dest)
    list_networks(db, project)
    drain_jobs(kinds=("reconcile",))
    return record_rel_for(rel)


def sited_network() -> pypsa.Network:
    """AC buses a0..a2, H2 buses h0/h1, one of each branch shape.

    `line1` and `tr1` are plain AC transmission. `dc1` is a transmission link
    with its own carrier. `electro1` is a conversion link (one AC port, one H2
    port). `conv3` is a three-port link transmitting AC (bus0/bus1) while also
    converting to H2 at bus2, so it counts `p_nom * efficiency2` there.
    `pipeline1` is H2-H2 transmission. Every carrier is registered and no
    member shares a name with one, which a record refuses.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add(
        "Carrier",
        [
            "AC",
            "H2",
            "AC line",
            "DC",
            "electrolysis",
            "threeport",
            "wind",
            "solar",
            "battery",
            "hydrogen storage",
            "H2 pipeline",
        ],
    )
    n.add("Bus", ["a0", "a1", "a2"], carrier="AC")
    n.add("Bus", ["h0", "h1"], carrier="H2")

    n.add("Line", "line1", bus0="a0", bus1="a1", s_nom=100.0, carrier="AC line")
    n.add("Transformer", "tr1", bus0="a1", bus1="a2", s_nom=50.0)
    n.add("Link", "dc1", bus0="a0", bus1="a2", carrier="DC", p_nom=20.0)
    n.add(
        "Link",
        "electro1",
        bus0="a0",
        bus1="h0",
        carrier="electrolysis",
        p_nom=10.0,
        efficiency=0.7,
    )
    n.add(
        "Link",
        "conv3",
        bus0="a0",
        bus1="a1",
        bus2="h0",
        carrier="threeport",
        p_nom=5.0,
        efficiency=0.5,
        efficiency2=0.3,
    )
    n.add("Link", "pipeline1", bus0="h0", bus1="h1", carrier="H2 pipeline", p_nom=12.0)
    n.add("Generator", "wind1", bus="a0", carrier="wind", p_nom=10.0)
    n.add("Generator", "solarX", bus="a1", carrier="solar", p_nom=5.0, active=False)
    n.add("StorageUnit", "batt1", bus="a2", carrier="battery", p_nom=15.0)
    n.add("Store", "store1", bus="h0", carrier="hydrogen storage", e_nom=8.0)
    n.add("Load", "load1", bus="a1")
    return n


def drop_record_rows(
    file: Path, where: str, params: list[object] | None = None
) -> None:
    """Delete the rows of one record parquet `file` matching the SQL `where`.

    A test-only surgical edit: a record's own writer always emits a row for
    every member, so a genuinely row-less one can only be made by editing the
    file. Rewritten through DuckDB itself so the column types survive, which a
    pandas round trip would not (an all-null column comes back as INTEGER).
    """
    scratch = file.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{file}') WHERE NOT ({where})) "
        f"TO '{scratch}' (FORMAT PARQUET)",
        params or [],
    )
    con.close()
    scratch.replace(file)


def drop_record_attributes(record: Path, names: list[str]) -> None:
    """Delete every row of the attributes `names` from `record`, owner map included.

    The owner map lists the attributes holding rows, so a record whose attribute
    files lose their rows but whose map keeps them is one no writer produces.
    Touches the manifest, since the record cache keys a record by its stamp.
    """
    for name in names:
        file = record / "attributes" / f"{name}.parquet"
        if file.exists():
            drop_record_rows(file, "true")
    drop_record_rows(
        record / "owner_map_rows.parquet", "list_contains(?, attribute)", [names]
    )
    (record / "manifest.json").touch()


def unconvertible_network() -> pypsa.Network:
    """A valid network the record format refuses: a Load and a Store share a name."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b0")
    n.add("Load", "x", bus="b0")
    n.add("Store", "x", bus="b0")
    return n


def clashing_network_file(
    path: Path, clashing: tuple[str, ...] = ("Load", "Store", "Link")
) -> Path:
    """A netCDF at ``path`` where a member of each ``clashing`` type reuses a bus name.

    netCDF export runs no clash check, so the file loads and only the record refuses
    the same-named Load and Store.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", ["b0", "b1"])
    for component in clashing:
        if component == "Link":
            n.add("Link", "b1", bus0="b0", bus1="b1", p_nom=1)
        else:
            n.add(component, "b0", bus="b0")
    path.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(path)
    return path


def two_period_network() -> pypsa.Network:
    """A two-investment-period network, two snapshots per period."""
    n = pypsa.Network()
    hours = pd.date_range("2020-01-01", periods=2, freq="h")
    n.set_snapshots(pd.MultiIndex.from_product([[2020, 2030], hours]))
    n.investment_periods = [2020, 2030]
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b", carrier="AC")
    n.add(
        "Generator",
        "g",
        bus="b",
        carrier="wind",
        p_nom=1.0,
        build_year=2020,
        lifetime=20,
    )
    n.add("Load", "l", bus="b", p_set=0.5)
    return n


def add_network(
    project: Project,
    *,
    name: str = "net",
    rel: str | None = None,
    source_run_id: uuid.UUID | None = None,
) -> str:
    """A ready, app-stamped network record in ``project``'s workdir; returns its path.

    The record is a one-bus network. ``source_run_id`` stamps it as a run's
    output, so `run_networks` lists it.
    """
    rel = rel or f"networks/{name}-{uuid.uuid4().hex[:8]}.record"
    stamp_record(project, rel, name=name, run_id=source_run_id)
    return rel


def stamp_record(
    project: Project,
    rel: str,
    *,
    name: str,
    run_id: uuid.UUID | None = None,
    source_path: str | None = None,
    network: pypsa.Network | None = None,
) -> None:
    """Write ``network`` (default a one-bus one) as a stamped record at ``rel``.

    It is written here rather than converted, since a conversion child takes seconds.
    """
    n = network
    if n is None:
        n = pypsa.Network(name=name)
        # datarecord refuses the default "now" snapshot, which is no timestamp.
        n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
        n.add("Bus", "b")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / f"{name}.nc"
        n.export_to_netcdf(source)
        stat = source.stat()
        with source.open("rb") as stream:
            digest = stream_digest(stream)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name=network_name(n.name) or name,
        origin="converted",
        source_path=source_path,
        source_size=stat.st_size,
        source_mtime_ns=stat.st_mtime_ns,
        source_sha256=digest,
        run_id=str(run_id) if run_id else None,
    )
    dest = project_dir(project) / rel
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(n, dest, stamp=stamp)


def convert_in_place(
    project: Project, rel: str, *, run_id: uuid.UUID | None = None
) -> str:
    """Convert the file at `rel` into the record beside it, returns the record path."""
    root = project_dir(project)
    record = record_rel_for(rel)
    convert_to_record(
        resolve_visible(project, rel, must_exist=True),
        root / record,
        staging_root=conversion_staging_root(project),
        origin="converted",
        source_path=rel,
        run_id=run_id,
        display_name=Path(rel).name,
        replace=True,
        currency=None,
    )
    return record


@cache
def _example_template(*, done: bool) -> tuple[Path, str]:
    """The `ac_dc_meshed` example as an unstamped record, and the network's name.

    Converted once per session, since a conversion takes seconds. Copy it, never
    hand it to a test.
    """

    def build(folder: Path) -> None:
        n = example_network("ac_dc_meshed")
        write_network_record(solved(n) if done else n, folder / "example.record")
        manifest = folder / "example.record" / "manifest.json"
        manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"meta": {}}))
        (folder / "name").write_text(n.name)

    folder = built_once("example-solved" if done else "example", build)
    return folder / "example.record", (folder / "name").read_text()


def _copy_example(dest: Path, *, done: bool, stamp: ConversionStamp | None) -> None:
    """Put a fresh copy of the example record at ``dest``, replacing what is there."""
    template, _ = _example_template(done=done)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(template, dest)
    # Rewritten even without a stamp: the manifest's mtime is the record's version.
    manifest = dest / "manifest.json"
    data = json.loads(manifest.read_text())
    data["meta"] = {"pypsa_app": stamp.model_dump()} if stamp else {}
    manifest.write_text(json.dumps(data))


def add_example_record(project: Project, rel: str, *, done: bool = True) -> str:
    """`add_record_network` with the example network, solved if ``done``."""
    _copy_example(project_dir(project) / rel, done=done, stamp=None)
    return rel


# The projects directory that last took each reusable example directory.
_example_users: dict[Path, Path] = {}


def _example_root(projects: Path) -> Path:
    """An emptied directory for a project under `projects`, the same in every test.

    A test's second project gets a second one.
    """
    root = next((r for r, user in _example_users.items() if user != projects), None)
    if root is None:
        root = Path(tempfile.mkdtemp(prefix="example-project-"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
    shutil.rmtree(root)
    root.mkdir()
    _example_users[root] = projects
    return root


def add_example_project(
    db: Session, owner: User, *, done: bool = True
) -> RecordedNetwork:
    """`add_project_record` with the example network, solved if ``done``.

    The project's directory links to one the process reuses, refilled here. Record
    reads are cached by resolved path and manifest mtime, both the same in every
    test, so the seconds of profiling the example are spent once. A record a test
    rewrites gets a new mtime and is read again.
    """
    project = add_project(db, owner)
    rel = "networks/example.record"
    root = _example_root(project_dir(project).parent)
    template, _ = _example_template(done=done)
    shutil.copytree(template, root / rel)
    project_dir(project).parent.mkdir(parents=True, exist_ok=True)
    project_dir(project).symlink_to(root)
    return RecordedNetwork(project.id, rel, project_dir(project) / rel, project)


def stamp_example_record(
    project: Project,
    rel: str,
    *,
    name: str,
    run_id: uuid.UUID | None = None,
    source_path: str | None = None,
    done: bool = True,
) -> None:
    """`stamp_record` with the example network, solved if ``done``."""
    _, network_name = _example_template(done=done)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name=network_name or name,
        origin="converted",
        source_path=source_path,
        run_id=str(run_id) if run_id else None,
    )
    _copy_example(project_dir(project) / rel, done=done, stamp=stamp)


def stamp_run_record(
    project: Project,
    run: Run,
    source: str,
    *,
    name: str | None = None,
    done: bool = True,
) -> str:
    """A record the run stamped from ``source``, solved unless ``done`` is false.

    Returns its project-relative path.
    """
    name = name or uuid.uuid4().hex[:8]
    rel = f"networks/{name}.record"
    stamp_example_record(
        project, rel, name=name, run_id=run.id, source_path=source, done=done
    )
    return rel


def break_record(record_dir: Path) -> None:
    """Garble the record's tables, so whatever profiles it raises, and assert that
    it does. The stamp stays, so a scan still lists the record."""
    for table in record_dir.rglob("*.parquet"):
        table.write_bytes(b"not parquet")
    with pytest.raises(RecordStatsError):
        record_profile(record_dir)


def corrupt_stamp(record_dir: Path, value: object) -> None:
    """Replace the record's stored stamp with the malformed ``value``, asserting
    `read_stamp` saw the change."""
    before = read_stamp(record_dir)
    manifest = record_dir / "manifest.json"
    data = json.loads(manifest.read_text())
    data["meta"]["pypsa_app"] = value
    manifest.write_text(json.dumps(data))
    assert read_stamp(record_dir) != before


@dataclass(frozen=True)
class RecordedNetwork:
    """A record in a project's workdir, addressed the way the API does."""

    project_id: uuid.UUID
    path: str
    record_dir: Path
    project: Project | None = None

    @property
    def ref(self) -> dict[str, str]:
        """The `project_id` and `network` fields a plot or statistics body carries."""
        return {"project_id": str(self.project_id), "network": self.path}

    def url(self, route: str = "") -> str:
        """The path-keyed route `route` (``"map"``, ``"export"``, ...)."""
        suffix = f"/{route}" if route else ""
        return f"/projects/{self.project_id}/networks{suffix}"

    def query(self, **params: object) -> dict[str, object]:
        """`params` plus this record's `path`, as the routes expect."""
        return {"path": self.path, **params}

    def get(
        self, client: TestClient, route: str = "", **params: object
    ) -> httpx.Response:
        return client.get(self.url(route), params=self.query(**params))


def add_project_record(
    db: Session, owner: User, network: pypsa.Network, rel: str | None = None
) -> RecordedNetwork:
    """A fresh project owned by ``owner`` holding ``network`` as a record."""
    project = add_project(db, owner)
    rel = rel or f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_network(project, rel, network)
    return RecordedNetwork(project.id, rel, project_dir(project) / rel, project)


def write_record_network(network: pypsa.Network, tmp_path: Path) -> RecordedNetwork:
    """Write ``network`` as a record in a new project's workdir.

    ``tmp_path`` is unused, kept so call sites read the same as before the
    record moved into the project.
    """
    del tmp_path
    with new_session() as db:
        system = db.scalar(select(User).where(User.username == "system"))
        project = add_project(db, system)
    rel = f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_network(project, rel, network)
    return RecordedNetwork(project.id, rel, project_dir(project) / rel)


def upload(client: TestClient, path: Path, project_id: str) -> str:
    """Upload ``path`` into ``project_id`` and return the converting entry's path."""
    res = client.post(
        f"/projects/{project_id}/networks/upload",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
    )
    assert res.status_code == 202, res.text
    return res.json()["path"]


def listing(client: TestClient, project_id: str | uuid.UUID) -> dict[str, dict]:
    """The project's network entries keyed by path."""
    res = client.get(f"/projects/{project_id}/networks")
    assert res.status_code == 200, res.text
    return {e["path"]: e for e in res.json()["data"]}


def settled(
    client: TestClient, project_id: str | uuid.UUID, path: str, state: str
) -> dict:
    """Poll the listing, running reconcile jobs, until ``path`` reaches ``state``."""

    def check() -> dict | None:
        entry = listing(client, project_id).get(path)
        if entry and entry["state"] == state:
            return entry
        drain_jobs(kinds=("reconcile",))
        return None

    return wait_for(
        check, timeout=60, interval=0.3, message=f"{path} never reached {state}"
    )


def cutout_stub_nc(path: Path) -> Path:
    """A netCDF at ``path`` shaped like an atlite cutout: gridded data, no
    ``network_`` global attribute, so it is not a PyPSA network."""
    import netCDF4

    path.parent.mkdir(parents=True, exist_ok=True)
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("x", 2)
        ds.createVariable("influx", "f8", ("x",))[:] = [1.0, 2.0]
        ds.module = "era5"
    return path


def add_record_network(project: Project, rel: str, network: pypsa.Network) -> str:
    """Write ``network`` as an unstamped record at ``rel`` in the project's
    workdir, the way a workflow would, and return ``rel``."""
    dest = project_dir(project) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(network, dest)
    return rel


def record_verdict(
    db: Session, project: Project, root: Path, rel: str, **fields: object
) -> None:
    """Record a verdict for the file at ``rel`` under ``root`` as it stands on disk."""
    stat = (root / rel).stat()
    verdict = NetworkSourceVerdict(
        size=stat.st_size, mtime_ns=stat.st_mtime_ns, **fields
    )
    set_verdict(db, project, rel, verdict)


def age_verdict(db: Session, project: Project, path: str) -> None:
    """Make the transient verdict on ``path`` due for its retry now.

    The database clock cannot be monkeypatched, so a test ages the row instead.
    """
    db.execute(
        update(NetworkSourceVerdict)
        .where(
            NetworkSourceVerdict.project_id == project.id,
            NetworkSourceVerdict.path == path,
        )
        .values(retry_at=db_now(timedelta(seconds=-1)))
    )
    db.commit()


def tiny(name: str = "tiny") -> pypsa.Network:
    n = pypsa.Network()
    n.name = name
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Bus", "b0")
    return n


def write_nc(path: Path, name: str = "tiny") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tiny(name).export_to_netcdf(path)
    return path


def skip_unless_case_sensitive(folder: Path) -> None:
    """Skip a test that needs two names differing only in case in one folder."""
    probe = folder / "case-probe"
    probe.touch()
    folded = (folder / "CASE-PROBE").exists()
    probe.unlink()
    if folded:
        pytest.skip("needs a case-sensitive filesystem")


def staged(project: Project, filename: str) -> str:
    """Stage an upload, finished with a stub body."""
    upload_id, path = stage_upload(project, filename)
    partial_upload_path(path).write_bytes(b"x")
    finish_staged_upload(path)
    return upload_id


def stage_file(project: Project, source: Path, *, name: str | None = None) -> str:
    """Stage and finish an upload holding the bytes of `source`."""
    upload_id, path = stage_upload(project, name or source.name)
    partial_upload_path(path).write_bytes(source.read_bytes())
    finish_staged_upload(path)
    return upload_id


def age_partial(path: Path) -> None:
    """Age the upload's partial file past the receiving grace."""
    old = time.time() - workdir_uploads._RECEIVING_GRACE_SECONDS - 60
    os.utime(partial_upload_path(path), (old, old))
