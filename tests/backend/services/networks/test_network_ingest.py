"""Every way a network enters a project, through the one conversion path.

Uploads (file and URL) land only a record in the project's `networks/` folder,
a single file opened from disk becomes a project of its own, and a filled
workflow converts the network files it brings. All of it is driven over the
project HTTP API and read back from the listing and the disk.
"""

from __future__ import annotations

import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import h5py
import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.api.routes.projects import local_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.errors import (
    DomainError,
    PayloadTooLargeError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    RunStatus,
    StorePublishRequest,
)
from pypsa_app.backend.services.networks import ingest
from pypsa_app.backend.services.networks.tables import component_page
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.uploads import stream_to_file_with_limit
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import read_stamp
from pypsa_app.backend.workdir.uploads import (
    finish_staged_upload,
    list_staged_uploads,
    partial_upload_path,
    stage_upload,
)
from tests.support.flows import local_git_origin
from tests.support.git import git, seed_workflow
from tests.support.jobs import drain_jobs
from tests.support.linked_files import add_reference, write_marker
from tests.support.networks import (
    listing,
    settled,
    stage_file,
    unconvertible_network,
    upload,
)
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pypsa
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (local_router, "/projects"),
        (projects_router, "/projects"),
        (networks_router, "/projects"),
    )


@pytest.fixture
def sources(sample_network: pypsa.Network, tmp_path: Path) -> dict[str, Path]:
    """The same tiny network in each accepted source format."""
    src = tmp_path / "sources"
    src.mkdir()
    paths = {".nc": src / "grid.nc"}
    sample_network.export_to_netcdf(paths[".nc"])
    return paths


@pytest.fixture
def corrupt_nc(tmp_path: Path) -> Path:
    path = tmp_path / "broken.nc"
    path.write_bytes(b"not netCDF at all")
    return path


@contextmanager
def mocked_http() -> Iterator[respx.MockRouter]:
    """respx, with calls to the local machine left alone."""
    with respx.mock as mock:
        mock.route(host__in=("127.0.0.1", "localhost")).pass_through()
        yield mock


def workdir_of(project_id: str | uuid.UUID) -> Path:
    return project_dir(Project(id=uuid.UUID(str(project_id)), name="p"))


def uploaded(
    client: TestClient,
    source: Path,
    project_id: str | uuid.UUID,
    record: str = "networks/grid.record",
) -> dict:
    """Upload `source`, run the reconcile job, and return the settled ready entry."""
    upload(client, source, str(project_id))
    return settled(client, project_id, record, "ready")


def upload_url(client: TestClient, project_id: str, url: str) -> httpx.Response:
    return client.post(f"/projects/{project_id}/networks/upload-url", json={"url": url})


def assert_networks_dir(root: Path, *names: str) -> None:
    """`networks/` holds exactly `names` (records and their sources), nothing staged."""
    assert sorted(child.name for child in (root / "networks").iterdir()) == sorted(
        names
    )
    staged = root / ".pypsa-app" / "uploads"
    assert not staged.exists() or not any(staged.iterdir())


# --- file upload ----------------------------------------------------------


def test_a_file_upload_keeps_its_record_and_source_side_by_side(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    suffix = ".nc"
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    path = upload(client, sources[suffix], str(project.id))
    assert path == f"networks/grid{suffix}"
    assert listing(client, project.id)[path]["state"] == "converting"
    entry = settled(client, project.id, "networks/grid.record", "ready")

    assert path not in listing(client, project.id)
    root = workdir_of(project.id)
    assert_networks_dir(root, "grid.record", f"grid{suffix}")
    assert entry["state"] == "ready"
    assert entry["origin"] == "upload"
    assert entry["name"]
    page = component_page(
        root / "networks" / "grid.record", "Generator", offset=0, limit=100
    )
    assert page.index == ["g0"]
    stamp = read_stamp(root / "networks" / "grid.record")
    assert stamp is not None
    assert stamp.source_path == f"networks/grid{suffix}"
    assert (root / stamp.source_path).is_file()


def test_an_upload_while_a_run_is_live_is_409(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    project = add_project(db, admin_user(db))
    add_live_run(db, project, RunStatus.RUNNING)

    res = TestClient(app).post(
        f"/projects/{project.id}/networks/upload",
        files={"file": ("grid.nc", sources[".nc"].read_bytes())},
    )

    assert res.status_code == 409, res.text
    assert not list_staged_uploads(project)


def test_an_unsupported_extension_is_refused_before_anything_is_staged(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        f"/projects/{project.id}/networks/upload",
        files={"file": ("grid.zip", b"PK\x03\x04")},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == "Only .nc files are accepted"
    assert not list_staged_uploads(project)


def test_an_upload_over_the_limit_is_a_413_and_leaves_nothing_staged(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", networks={"max_upload_size_mb": 1})
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        f"/projects/{project.id}/networks/upload",
        files={"file": ("big.nc", b"x" * (2 * 1024 * 1024))},
    )

    assert res.status_code == 413, res.text
    assert not list_staged_uploads(project)


def test_a_corrupt_upload_lists_failed_and_leaves_no_record(
    app: FastAPI, corrupt_nc: Path, db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    path = upload(client, corrupt_nc, str(project.id))
    entry = settled(client, project.id, path, "failed")

    assert path == "networks/broken.nc"
    assert entry["error"]
    assert "/" not in entry["error"]
    root = workdir_of(project.id)
    assert not (root / "networks").exists() or not any((root / "networks").iterdir())
    assert not list_staged_uploads(project)

    res = client.delete(f"/projects/{project.id}/networks", params={"path": path})

    assert res.status_code == 200, res.text
    assert path not in listing(client, project.id)


def test_a_corrupt_upload_under_a_taken_name_lists_failed_beside_the_network(
    app: FastAPI, sources: dict[str, Path], corrupt_nc: Path, db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    uploaded(client, sources[".nc"], project.id)

    path = upload(
        client, corrupt_nc.rename(corrupt_nc.with_name("grid.nc")), str(project.id)
    )
    drain_jobs(kinds=("reconcile",))
    entries = listing(client, project.id)

    assert path == "networks/grid.nc"
    assert set(entries) == {"networks/grid.record", path}
    assert entries["networks/grid.record"]["state"] == "ready"
    assert entries[path]["state"] == "failed"
    assert entries[path]["error"] == "grid.nc could not be read as a NetCDF file"

    res = client.delete(f"/projects/{project.id}/networks", params={"path": path})

    assert res.status_code == 200, res.text
    assert set(listing(client, project.id)) == {"networks/grid.record"}
    assert_networks_dir(workdir_of(project.id), "grid.nc", "grid.record")


def test_an_upload_with_data_in_another_file_lists_failed_with_the_reason(
    app: FastAPI, sources: dict[str, Path], tmp_path: Path, db: Session
) -> None:
    linked = tmp_path / "linked.nc"
    shutil.copy(sources[".nc"], linked)
    with h5py.File(linked, "r+") as f:
        add_reference(f, "storage", write_marker(tmp_path / "outside"))
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    path = upload(client, linked, str(project.id))
    entry = settled(client, project.id, path, "failed")

    assert "external storage" in entry["error"]
    assert "/" not in entry["error"]
    root = workdir_of(project.id)
    assert not (root / "networks").exists() or not any((root / "networks").iterdir())


def test_an_unconvertible_network_lists_failed_without_naming_a_path(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    unconvertible_network().export_to_netcdf(tmp_path / "toy.nc")
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    path = upload(client, tmp_path / "toy.nc", str(project.id))
    entry = settled(client, project.id, path, "failed")

    assert "labels claimed by more than one category" in entry["error"]
    assert str(tmp_path) not in entry["error"]
    assert not list_staged_uploads(project)


def test_an_upload_and_a_delete_each_request_a_publish(
    app: FastAPI,
    sources: dict[str, Path],
    db: Session,
) -> None:
    settings_override(mode="server")
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    upload(client, sources[".nc"], str(project.id))
    db.expire_all()
    # Only once the record exists, so a publish never carries half an upload.
    assert db.scalars(select(StorePublishRequest.cause)).all() == []
    settled(client, project.id, "networks/grid.record", "ready")
    db.expire_all()
    assert db.scalars(select(StorePublishRequest.cause)).all() == ["upload"]
    res = client.delete(
        f"/projects/{project.id}/networks", params={"path": "networks/grid.record"}
    )

    assert res.status_code == 200, res.text
    db.expire_all()
    causes = db.scalars(
        select(StorePublishRequest.cause).order_by(StorePublishRequest.created_at)
    ).all()
    assert causes == ["upload", "write"]


def test_a_viewer_cannot_upload(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    project = add_project(db, add_user(db))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        f"/projects/{project.id}/networks/upload",
        files={"file": ("grid.nc", sources[".nc"].read_bytes())},
    )

    assert res.status_code == 403


def test_an_upload_into_an_unknown_project_is_404(
    app: FastAPI, sources: dict[str, Path]
) -> None:
    res = TestClient(app).post(
        f"/projects/{uuid.uuid4()}/networks/upload",
        files={"file": ("grid.nc", sources[".nc"].read_bytes())},
    )

    assert res.status_code == 404


# --- URL upload -----------------------------------------------------------


@pytest.fixture
def public_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the DNS-resolving SSRF probe, so the mocked hosts need no network."""
    monkeypatch.setattr(ingest, "validate_external_url", lambda _url: None)


@pytest.mark.usefixtures("public_urls")
def test_a_url_upload_keeps_its_record_and_source_side_by_side(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    suffix = ".nc"
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    url = f"https://example.com/data/grid{suffix}"

    with mocked_http() as mock:
        mock.get(url).mock(
            return_value=httpx.Response(200, content=sources[suffix].read_bytes())
        )
        res = upload_url(client, str(project.id), url)
        assert res.status_code == 202, res.text
        assert res.json()["state"] == "converting"
        settled(client, project.id, "networks/grid.record", "ready")

    assert_networks_dir(workdir_of(project.id), "grid.record", f"grid{suffix}")
    assert listing(client, project.id)["networks/grid.record"]["origin"] == "upload"


def test_a_url_of_an_unsupported_type_is_refused(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))

    res = upload_url(TestClient(app), str(project.id), "https://example.com/grid.zip")

    assert res.status_code == 422
    assert res.json()["detail"] == "Only .nc files are accepted"
    assert not list_staged_uploads(project)


@pytest.mark.usefixtures("public_urls")
def test_a_failing_remote_server_lists_its_status(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    url = "https://example.com/grid.nc"

    with mocked_http() as mock:
        mock.get(url).mock(return_value=httpx.Response(404))
        res = upload_url(client, str(project.id), url)
        entry = settled(client, project.id, res.json()["path"], "failed")

    assert entry["error"] == "The remote server answered 404"
    assert not list_staged_uploads(project)


def test_a_url_to_a_private_address_is_refused(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))

    res = upload_url(TestClient(app), str(project.id), "http://127.0.0.1/grid.nc")

    assert res.status_code == 422
    assert not list_staged_uploads(project)


# --- the shared gates -----------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("net.nc", ".nc"), ("NET.NC", ".nc")],
)
def test_accepted_extensions_are_normalized(filename: str, expected: str) -> None:
    assert ingest.check_source_suffix(filename) == expected


@pytest.mark.parametrize("filename", ["net.zip", "net", "net.csv"])
def test_other_extensions_are_refused_naming_the_accepted_ones(filename: str) -> None:
    with pytest.raises(UnprocessableError, match=r"Only \.nc files are accepted"):
        ingest.check_source_suffix(filename)


REFUSALS = {
    "grid.h5": (
        "HDF5 networks are not read, only .nc networks are accepted. Convert it "
        'with: pypsa.Network("grid.h5").export_to_netcdf("grid.nc")'
    ),
    "grid.xlsx": (
        "Excel networks are not read, only .nc networks are accepted. Convert it "
        'with: pypsa.Network("grid.xlsx").export_to_netcdf("grid.nc")'
    ),
    "GRID.XLSX": (
        "Excel networks are not read, only .nc networks are accepted. Rename the "
        "file to GRID.xlsx, then convert it with: "
        'pypsa.Network("GRID.xlsx").export_to_netcdf("GRID.nc")'
    ),
}


@pytest.mark.usefixtures("public_urls")
@pytest.mark.parametrize("name", REFUSALS)
def test_an_upload_in_another_format_shows_how_to_convert_it(
    app: FastAPI, db: Session, name: str
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    for res in (
        post_file(client, str(project.id), name),
        upload_url(client, str(project.id), f"https://example.com/data/{name}?v=1"),
    ):
        assert res.status_code == 422, res.text
        assert res.json()["detail"] == REFUSALS[name]
    assert not list_staged_uploads(project)


@pytest.mark.parametrize(
    ("name", "detail"),
    [
        *REFUSALS.items(),
        (
            'my "grid".h5',
            (
                "HDF5 networks are not read, only .nc networks are accepted. Convert "
                r'it with: pypsa.Network("my \"grid\".h5")'
                r'.export_to_netcdf("my \"grid\".nc")'
            ),
        ),
    ],
)
def test_opening_another_format_shows_how_to_convert_it(
    app: FastAPI, db: Session, tmp_path: Path, name: str, detail: str
) -> None:
    (tmp_path / name).write_bytes(b"x")
    before = set(db.scalars(select(Project.id)))

    res = TestClient(app).post(
        "/projects/open-file", json={"path": str(tmp_path / name)}
    )

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == detail
    db.expire_all()
    assert set(db.scalars(select(Project.id))) == before


def test_an_hdf5_upload_staged_before_the_update_fails_unopened(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "grid.h5"
    with h5py.File(source, "w") as f:
        f.create_group("network")
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    stage_file(project, source)

    def opened(*_: object, **__: object) -> None:
        pytest.fail("the staged file was opened")

    monkeypatch.setattr(h5py, "File", opened)

    entry = settled(client, project.id, "networks/grid.h5", "failed")

    assert entry["error"] == REFUSALS["grid.h5"]
    assert not list_staged_uploads(project)


def test_stream_writes_all_chunks(tmp_path: Path) -> None:
    dest = tmp_path / "out.bin"

    written = stream_to_file_with_limit([b"ab", b"", b"cde"], dest, max_bytes=100)

    assert written == 5
    assert dest.read_bytes() == b"abcde"


def test_stream_raises_when_the_limit_is_exceeded(tmp_path: Path) -> None:
    with pytest.raises(PayloadTooLargeError, match="too large"):
        stream_to_file_with_limit(
            [b"x" * 6, b"y" * 6], tmp_path / "toobig.bin", max_bytes=10
        )


# --- single-file open -----------------------------------------------------


def snapshot(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir())}


def test_an_opened_file_is_copied_into_a_project_of_its_own(
    app: FastAPI, sources: dict[str, Path]
) -> None:
    client = TestClient(app)
    original = sources[".nc"]
    before = snapshot(original.parent)

    res = client.post("/projects/open-file", json={"path": str(original)})

    assert res.status_code == 201, res.text
    project_id = res.json()["id"]
    assert res.json()["name"] == "grid"
    entry = settled(client, project_id, "networks/grid.record", "ready")
    assert_networks_dir(workdir_of(project_id), "grid.record", "grid.nc")
    assert entry["origin"] == "upload"
    kept = workdir_of(project_id) / "networks" / "grid.nc"
    assert kept.read_bytes() == original.read_bytes()
    assert kept.stat().st_ino != original.stat().st_ino
    with kept.open("wb") as handle:
        handle.write(b"clobbered")
    assert snapshot(original.parent) == before


def test_every_open_is_a_new_project(app: FastAPI, sources: dict[str, Path]) -> None:
    client = TestClient(app)
    body = {"path": str(sources[".nc"])}

    first = client.post("/projects/open-file", json=body)
    second = client.post("/projects/open-file", json=body)

    assert first.json()["id"] != second.json()["id"]


def test_an_uppercase_suffix_opens(
    app: FastAPI, sample_network: pypsa.Network, tmp_path: Path
) -> None:
    source = tmp_path / "STUDY.NC"
    sample_network.export_to_netcdf(tmp_path / "study.nc")
    (tmp_path / "study.nc").rename(source)

    client = TestClient(app)
    res = client.post("/projects/open-file", json={"path": str(source)})

    assert res.status_code == 201, res.text
    settled(client, res.json()["id"], "networks/STUDY.record", "ready")
    assert_networks_dir(workdir_of(res.json()["id"]), "STUDY.record", "STUDY.NC")


def test_an_unreadable_file_refuses_the_open(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    unreadable = tmp_path / "locked.nc"
    unreadable.write_bytes(b"x")
    before = set(db.scalars(select(Project.id)))

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(
        "pypsa_app.backend.services.projects.local.shutil.copy2", refuse
    )

    res = TestClient(app).post("/projects/open-file", json={"path": str(unreadable)})

    assert res.status_code == 422
    assert "locked.nc" in res.json()["detail"]
    db.expire_all()
    assert set(db.scalars(select(Project.id))) == before
    assert not any(settings.projects_path.glob("*")) or all(
        child.name.startswith(".") for child in settings.projects_path.iterdir()
    )
    assert unreadable.read_bytes() == b"x"


def test_a_corrupt_network_opens_as_a_project_with_a_failed_entry(
    app: FastAPI, corrupt_nc: Path
) -> None:
    client = TestClient(app)

    res = client.post("/projects/open-file", json={"path": str(corrupt_nc)})

    assert res.status_code == 201, res.text
    entry = settled(client, res.json()["id"], "networks/broken.nc", "failed")
    assert entry["error"]
    assert corrupt_nc.read_bytes() == b"not netCDF at all"


@pytest.mark.parametrize(("name", "status"), [("notes.txt", 422), ("missing.nc", 404)])
def test_opening_something_that_is_no_network_file_is_refused(
    app: FastAPI, tmp_path: Path, name: str, status: int
) -> None:
    (tmp_path / "notes.txt").write_text("x")

    res = TestClient(app).post(
        "/projects/open-file", json={"path": str(tmp_path / name)}
    )

    assert res.status_code == status


def test_opening_a_relative_path_is_refused(app: FastAPI) -> None:
    res = TestClient(app).post("/projects/open-file", json={"path": "grid.nc"})

    assert res.status_code == 422


# --- ingest hardening ------------------------------------------------------


def post_file(client: TestClient, project_id: str, filename: str) -> httpx.Response:
    return client.post(
        f"/projects/{project_id}/networks/upload",
        files={"file": (filename, b"x", "application/octet-stream")},
    )


@pytest.mark.parametrize("filename", [".grid.nc", "a" * 201 + ".nc", "é" * 100 + ".nc"])
def test_an_unusable_file_name_is_a_422_on_both_routes(
    app: FastAPI, db: Session, filename: str
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    assert post_file(client, str(project.id), filename).status_code == 422
    res = upload_url(client, str(project.id), f"https://example.com/{filename}")
    assert res.status_code == 422, res.text
    assert not list_staged_uploads(project)


def test_a_nul_in_a_file_name_is_a_domain_error(db: Session) -> None:
    project = add_project(db, admin_user(db))

    with pytest.raises(DomainError, match="NUL"):
        ingest.stage_upload_file(db, editor_access(project), "a\x00b.nc", iter([b"x"]))

    assert not list_staged_uploads(project)


def test_a_dot_prefixed_file_cannot_be_opened(
    app: FastAPI, sources: dict[str, Path], tmp_path: Path
) -> None:
    hidden = tmp_path / ".grid.nc"
    hidden.write_bytes(sources[".nc"].read_bytes())

    res = TestClient(app).post("/projects/open-file", json={"path": str(hidden)})

    assert res.status_code == 422
    assert "dot" in res.json()["detail"]


def test_an_upload_skips_a_name_a_source_file_would_convert_to(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    root = workdir_of(project.id)
    (root / "networks").mkdir(parents=True)
    (root / "networks" / "grid.nc").write_bytes(b"unconverted")

    uploaded(client, sources[".nc"], project.id, "networks/grid-2.record")

    assert (root / "networks" / "grid-2.record").is_dir()
    assert not (root / "networks" / "grid.record").exists()


def test_an_upload_before_the_fill_leaves_an_empty_git_dir_empty(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    root = workdir_of(project.id)
    (root / ".git").mkdir(parents=True)

    uploaded(client, sources[".nc"], project.id)

    assert not any((root / ".git").iterdir())


def test_a_staged_upload_under_a_live_run_converts_after_the_run_ends(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    _upload_id, staged = stage_upload(project, "grid.nc")
    partial_upload_path(staged).write_bytes(sources[".nc"].read_bytes())
    finish_staged_upload(staged)
    run = add_live_run(db, project, RunStatus.RUNNING)

    held = listing(client, project.id)
    drain_jobs(kinds=("reconcile",))

    assert held["networks/grid.nc"]["state"] == "converting"
    assert listing(client, project.id)["networks/grid.nc"]["state"] == "converting"
    assert not (workdir_of(project.id) / "networks" / "grid.record").exists()
    run.status = RunStatus.COMPLETED
    db.commit()
    settled(client, project.id, "networks/grid.record", "ready")


def test_a_staging_dir_without_a_file_is_not_listed(db: Session) -> None:
    project = add_project(db, admin_user(db))
    upload_id, _staged = stage_upload(project, "pending.nc")

    assert not list_staged_uploads(project)
    with pytest.raises(DomainError):
        workdir_uploads.staged_upload_path(project, upload_id)


# --- workflow checkout -------------------------------------------------------


def test_a_checkout_after_an_upload_keeps_the_upload_and_converts_the_checkout(
    app: FastAPI, sources: dict[str, Path], sample_network: pypsa.Network, db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    uploaded(client, sources[".nc"], project.id)
    origin = Path(local_git_origin())
    sample_network.export_to_netcdf(origin / "base.nc")
    git("add", "-A", cwd=origin)
    git("commit", "-q", "-m", "network", cwd=origin)

    seed_workflow(project.id, origin)

    base = settled(client, project.id, "base.record", "ready")
    assert base["origin"] == "converted"
    assert listing(client, project.id)["networks/grid.record"]["state"] == "ready"
    root = workdir_of(project.id)
    assert (root / "networks" / "grid.record").is_dir()
    assert (root / "base.record").is_dir()


# --- deletion -------------------------------------------------------------


def test_deleting_a_project_removes_its_records(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    uploaded(client, sources[".nc"], project.id)
    root = workdir_of(project.id)
    assert (root / "networks" / "grid.record").is_dir()

    res = client.delete(f"/projects/{project.id}")

    assert res.status_code == 200, res.text
    assert not root.exists()
