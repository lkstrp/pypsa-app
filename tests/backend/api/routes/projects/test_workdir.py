"""Project routes: the working directory, upload and workflow files."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.models import (
    Project,
    User,
    UserStatus,
)
from pypsa_app.backend.workdir.paths import (
    project_dir,
)
from tests.support.git import mark_checkout
from tests.support.settings import settings_override
from tests.support.users import (
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (UserStatus.PENDING, ErrorCode.ACCOUNT_PENDING),
        (UserStatus.DISABLED, ErrorCode.ACCOUNT_DISABLED),
    ],
)
def test_a_non_active_user_gets_403_with_the_account_code(
    app: FastAPI, db: Session, status: UserStatus, code: ErrorCode
) -> None:
    authenticate_as(app, add_user(db, status=status))

    res = TestClient(app).get("/projects/")

    assert res.status_code == 403
    assert res.json()["code"] == code


def test_upload_over_the_limit_is_a_413(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    project.workflow_sha = "a" * 40
    db.commit()
    mark_checkout(project_dir(project))
    settings_override(mode="server", networks={"max_upload_size_mb": 1})

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": "big.bin"},
        files={
            "file": (
                "big.bin",
                b"x" * (2 * 1024 * 1024),
                "application/octet-stream",
            )
        },
    )

    assert res.status_code == 413, res.text
    assert not (project_dir(project) / "big.bin").exists()


def test_an_upload_to_an_unfilled_project_fills_it_first(
    app: FastAPI, unfilled_env: tuple[Session, User, Project]
) -> None:
    _db, _user, project = unfilled_env
    root = project_dir(project)

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": "notes.txt"},
        files={"file": ("notes.txt", b"mine", "text/plain")},
    )

    assert res.status_code == 201, res.text
    assert (root / "notes.txt").read_text() == "mine"
    assert (root / "Snakefile").exists()


def test_an_upload_to_an_unwritable_path_is_a_4xx(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory, a dot, an overlong name and path, and a NUL, with a tier or not."""
    project = add_project(db, admin_user(db))
    project.workflow_sha = "a" * 40
    db.commit()
    mark_checkout(project_dir(project))
    (project_dir(project) / "adir").mkdir()
    client = TestClient(app, raise_server_exceptions=False)
    expected = {
        "adir": 409,
        ".": 422,
        "x" * 300: 422,
        "/".join(["a" * 200] * 25): 422,
        "a\x00b": 422,
    }

    def codes() -> dict[str, int]:
        return {
            path: client.post(
                f"/projects/{project.id}/workdir/files",
                data={"path": path},
                files={"file": ("f.txt", b"x", "application/octet-stream")},
            ).status_code
            for path in expected
        }

    assert codes() == expected
    monkeypatch.setattr(
        "pypsa_app.backend.services.projects.workdir.bucket", lambda: object()
    )
    assert codes() == expected
    assert (project_dir(project) / "adir").is_dir()


@pytest.mark.parametrize(
    ("path", "status", "fragment"),
    [
        ("relative/path", 422, "path must be absolute"),
        ("does-not-exist", 404, "Directory not found"),
    ],
)
def test_browse_refuses_a_relative_or_missing_directory(
    app: FastAPI, tmp_path: Path, path: str, status: int, fragment: str
) -> None:
    if path == "does-not-exist":
        path = str(tmp_path / path)

    res = TestClient(app).get("/projects/browse", params={"path": path})

    assert res.status_code == status, res.text
    assert fragment in res.json()["detail"]


@pytest.mark.parametrize(("length", "status"), [(512, 201), (513, 422)])
def test_an_upload_path_takes_at_most_512_characters(
    app: FastAPI, db: Session, length: int, status: int
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    project.workflow_sha = "a" * 40
    db.commit()
    mark_checkout(project_dir(project))
    path = f"{'a' * 200}/{'b' * 200}/" + "c" * (length - 402)

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": path},
        files={"file": ("f", b"x", "application/octet-stream")},
    )

    assert res.status_code == status, res.text
