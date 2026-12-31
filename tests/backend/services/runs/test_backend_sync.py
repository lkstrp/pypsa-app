"""Startup backend-sync (`sync_backends`, `load_configured_backends`), plus
dispatch by type (`compute_backend_for`).

Boot does not probe any compute backend. `/health`'s `checks["exec_host"]`
(`tests/backend/observability/test_health.py`)
asks the exec host itself, outside this module.

The lifespan assertion (a real `create_app` run syncing the rows) lives in
`test_run_reconcile.py`, extending its existing lifespan test.
"""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, UnavailableError
from pypsa_app.backend.models import ComputeBackendRow, Run, RunStatus, User
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.accounts.users import set_backend_allowlist
from pypsa_app.backend.services.runs.backend_sync import (
    LOCAL_BACKEND_NAME,
    fail_orphaned_runs,
    load_configured_backends,
    sync_backends,
)
from pypsa_app.backend.services.runs.backends import (
    default_backend,
    get_user_backends,
    select_backend,
)
from pypsa_app.backend.services.runs.compute.adapter import ComputeAdapter
from pypsa_app.backend.services.runs.compute.kinds.local import LocalBackendSpec
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute.resolve import (
    compute_backend_for,
    resolve_backend,
)
from pypsa_app.backend.services.runs.status import REASON_LOCAL_BACKEND_OFF
from pypsa_app.backend.settings import settings
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, admin_user


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg."""
    return {"mode": "local"}


def add_backend(
    db: Session,
    name: str,
    *,
    type_: str = "local",
    is_active: bool = True,
) -> ComputeBackendRow:
    backend = ComputeBackendRow(name=name, type=type_, is_active=is_active)
    db.add(backend)
    db.commit()
    return backend


def slurm_spec(name: str = "cluster") -> SlurmSshBackendSpec:
    return SlurmSshBackendSpec(
        name=name,
        type="slurm-ssh",
        host="cluster.invalid",
        user="runner",
        key_path="/keys/id_ed25519",
        known_hosts="/keys/known_hosts",
        remote_root="/scratch/pypsa-app",
    )


# --- sync_backends -----------------------------------------------------------


def test_sync_backends_carries_the_default_flag_both_ways(db: Session) -> None:
    plain = slurm_spec("plain")
    flagged = slurm_spec("flagged")
    flagged.default = True

    rows = {r.name: r for r in sync_backends(db, [plain, flagged])}
    assert (rows["plain"].is_default, rows["flagged"].is_default) == (False, True)

    plain.default, flagged.default = True, False
    rows = {r.name: r for r in sync_backends(db, [plain, flagged])}
    assert (rows["plain"].is_default, rows["flagged"].is_default) == (True, False)


def test_default_backend_prefers_the_flagged_row_over_the_sentinel(db: Session) -> None:
    local = add_backend(db, LOCAL_BACKEND_NAME)
    a = add_backend(db, "a", type_="slurm-ssh")
    b = add_backend(db, "b", type_="slurm-ssh")

    assert default_backend([local, a, b]) is local
    b.is_default = True
    assert default_backend([local, a, b]) is b
    assert default_backend([local, a]) is local
    assert default_backend([a, b]) is b
    assert default_backend([a]) is a


def test_sync_backends_refuses_an_unregistered_kind(db: Session) -> None:
    spec = slurm_spec()
    spec.type = "z3"

    with pytest.raises(UnavailableError, match="z3"):
        sync_backends(db, [spec])


@pytest.mark.parametrize(
    ("spec", "name", "kind"),
    [
        (LocalBackendSpec(), LOCAL_BACKEND_NAME, "local"),
        (slurm_spec(), "cluster", "slurm-ssh"),
    ],
    ids=["local", "slurm-ssh"],
)
def test_sync_backends_inserts_an_active_row_per_spec(
    db: Session, spec: LocalBackendSpec | SlurmSshBackendSpec, name: str, kind: str
) -> None:
    rows = sync_backends(db, [spec])

    assert [r.name for r in rows] == [name]
    assert rows[0].type == kind
    assert rows[0].is_active is True


def test_sync_backends_deactivates_a_row_no_longer_configured(db: Session) -> None:
    add_backend(db, "stale")

    rows = sync_backends(db, [slurm_spec("fresh")])

    by_name = {r.name: r for r in rows}
    assert by_name["stale"].is_active is False
    assert by_name["fresh"].is_active is True


def test_sync_backends_reactivates_a_row_configured_again(db: Session) -> None:
    add_backend(db, "cluster", is_active=False)

    rows = sync_backends(db, [slurm_spec("cluster")])

    assert rows[0].is_active is True
    assert rows[0].type == "slurm-ssh"


def test_sync_backends_commits(db: Session) -> None:
    sync_backends(db, [slurm_spec("cluster")])

    with new_session() as fresh:
        assert fresh.scalars(select(ComputeBackendRow.name)).all() == ["cluster"]


def test_sync_backends_second_sync_of_local_spec_reuses_the_row(db: Session) -> None:
    first = sync_backends(db, [LocalBackendSpec()])
    second = sync_backends(db, [LocalBackendSpec()])

    assert first[0].id == second[0].id
    rows = db.scalars(select(ComputeBackendRow)).all()
    assert len(rows) == 1


def _visible_to_a_member(db: Session) -> list[str]:
    return [row.name for row in get_user_backends(add_user(db), db)]


def _set_access(db: Session, name: str, *users: User, restricted: bool) -> None:
    row = db.scalars(
        select(ComputeBackendRow).where(ComputeBackendRow.name == name)
    ).one()
    set_backend_allowlist(
        db,
        row,
        restricted=restricted,
        user_ids=[user.id for user in users],
        actor=admin_user(db),
    )


def test_a_new_file_entry_is_closed_in_server_mode_until_an_admin_opens_it(
    db: Session,
) -> None:
    settings_override(mode="server")
    specs = [LocalBackendSpec(), slurm_spec("cluster")]

    sync_backends(db, specs)
    assert _visible_to_a_member(db) == [LOCAL_BACKEND_NAME]

    _set_access(db, "cluster", restricted=False)
    assert _visible_to_a_member(db) == ["cluster", LOCAL_BACKEND_NAME]

    sync_backends(db, specs)
    assert _visible_to_a_member(db) == ["cluster", LOCAL_BACKEND_NAME]


def test_a_closed_local_backend_stays_closed_over_a_sync(db: Session) -> None:
    settings_override(mode="server")
    sync_backends(db, [LocalBackendSpec()])
    _set_access(db, LOCAL_BACKEND_NAME, restricted=True)

    sync_backends(db, [LocalBackendSpec()])

    assert _visible_to_a_member(db) == []


def test_a_new_file_entry_is_open_in_local_mode(db: Session) -> None:
    sync_backends(db, [slurm_spec("cluster")])

    assert _visible_to_a_member(db) == ["cluster"]


def test_a_renamed_entry_starts_closed_and_the_old_row_keeps_its_list(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    settings_override(mode="server")
    listed = add_user(db)
    sync_backends(db, [slurm_spec("old")])
    _set_access(db, "old", listed, restricted=True)

    # The second pass is a later boot, which must not warn again.
    for _ in range(2):
        sync_backends(db, [slurm_spec("new")])

    assert get_user_backends(listed, db) == []
    [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
    assert "old" in warning.getMessage()

    sync_backends(db, [slurm_spec("old")])
    assert [row.name for row in get_user_backends(listed, db)] == ["old"]
    assert _visible_to_a_member(db) == []


def test_retiring_a_restricted_row_that_lists_nobody_warns(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    settings_override(mode="server")
    sync_backends(db, [slurm_spec("old")])

    sync_backends(db, [slurm_spec("new")])

    [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
    assert "old" in warning.getMessage()


# --- compute_backend_for ---------------------------------------------------------


def test_compute_backend_for_local_returns_the_local_adapter() -> None:
    row = ComputeBackendRow(name="local", type="local", is_active=True)

    assert isinstance(compute_backend_for(row, uuid.uuid4()), ComputeAdapter)


def test_compute_backend_for_slurm_ssh_raises_unavailable_when_not_declared(
    engine_db: Session,
) -> None:
    """`engine_db` points `settings.data_dir` at an empty
    `tmp_path`, so no `backends.yaml` exists and the row's name matches
    nothing.
    """
    row = ComputeBackendRow(name="cluster", type="slurm-ssh", is_active=True)

    with pytest.raises(UnavailableError) as exc_info:
        compute_backend_for(row, uuid.uuid4())

    assert "cluster" in exc_info.value.detail


def test_compute_backend_for_slurm_ssh_returns_the_adapter_when_declared(
    engine_db: Session,
) -> None:
    settings.backends_file_path.write_text("""\
backends:
  - name: cluster
    type: slurm-ssh
    host: cluster.invalid
    user: runner
    key_path: /keys/id_ed25519
    known_hosts: /keys/known_hosts
    remote_root: /scratch/pypsa-app
""")
    row = ComputeBackendRow(name="cluster", type="slurm-ssh", is_active=True)

    backend = compute_backend_for(row, uuid.uuid4())

    assert isinstance(backend, ComputeAdapter)


# --- load_configured_backends ---------------------------------------------------

_CLUSTER_ENTRY = "- {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"


def test_load_configured_backends_syncs_the_sentinel_and_the_file_in_local_mode(
    db: Session,
) -> None:
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)

    rows = load_configured_backends(db)

    by_name = {r.name: r for r in rows}
    assert set(by_name) == {LOCAL_BACKEND_NAME, "cluster"}
    assert all(r.is_active for r in rows)
    assert by_name["cluster"].type == "slurm-ssh"
    assert by_name[LOCAL_BACKEND_NAME].type == "local"


def test_load_configured_backends_retires_an_entry_removed_from_the_file(
    db: Session,
) -> None:
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    load_configured_backends(db)

    settings.backends_file_path.write_text("backends: []\n")
    rows = load_configured_backends(db)

    cluster = next(r for r in rows if r.name == "cluster")
    assert cluster.is_active is False
    with pytest.raises(UnavailableError, match="inactive"):
        resolve_backend(cluster, uuid.uuid4())


def test_load_configured_backends_fails_on_an_explicit_missing_file(
    db: Session,
) -> None:
    settings_override(mode="server", runs={"backends_file": "/nowhere/backends.yaml"})

    with pytest.raises(UnavailableError, match="does not exist"):
        load_configured_backends(db)


def test_load_configured_backends_fails_on_a_malformed_file(db: Session) -> None:
    settings.backends_file_path.write_text("not-a-backends-document: true\n")

    with pytest.raises(UnavailableError, match="backends"):
        load_configured_backends(db)


@pytest.mark.parametrize(
    ("overrides", "has_sentinel"),
    [
        ({"mode": "server", "runs": {"exec_runtime": "disabled"}}, False),
        ({"mode": "server", "runs": {"exec_runtime": "unsafe-process"}}, True),
        ({"mode": "local"}, True),
    ],
)
def test_load_configured_backends_inserts_the_sentinel_with_a_local_backend(
    db: Session, overrides: dict[str, object], *, has_sentinel: bool
) -> None:
    settings_override(**overrides)

    names = {r.name for r in load_configured_backends(db) if r.is_active}

    assert (LOCAL_BACKEND_NAME in names) is has_sentinel


def test_load_configured_backends_follows_a_live_backends_file_edit(
    db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", runs={"exec_runtime": "unsafe-process"})
    first = tmp_path / "a.yaml"
    first.write_text(
        "backends:\n- {name: first, type: slurm-ssh, host: cluster.invalid}\n"
    )
    second = tmp_path / "b.yaml"
    second.write_text(
        "backends:\n- {name: second, type: slurm-ssh, host: cluster.invalid}\n"
    )
    runtime_settings.write(db, {"runs.backends_file": str(first)}, actor="admin")
    load_configured_backends(db)

    runtime_settings.write(db, {"runs.backends_file": str(second)}, actor="admin")
    rows = {r.name: r for r in load_configured_backends(db)}

    assert rows["first"].is_active is False
    assert rows["second"].is_active is True


# --- runs.local_enabled ---------------------------------------------------------

_EXEC_HOST = {"exec_host_url": "http://exec-host:8000", "exec_host_secret": "s" * 16}


def _server_with_local(*, enabled: bool) -> None:
    settings_override(
        mode="server",
        runs={
            "exec_runtime": "unsafe-process",
            "local_enabled": enabled,
            **_EXEC_HOST,
        },
    )


def test_load_configured_backends_retires_local_when_the_setting_is_off(
    db: Session,
) -> None:
    _server_with_local(enabled=True)
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    load_configured_backends(db)

    _server_with_local(enabled=False)
    rows = {r.name: r for r in load_configured_backends(db)}

    assert rows[LOCAL_BACKEND_NAME].is_active is False
    assert rows["cluster"].is_active is True


def test_load_configured_backends_reactivates_local_when_the_setting_is_back_on(
    db: Session,
) -> None:
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    _server_with_local(enabled=False)
    add_backend(db, LOCAL_BACKEND_NAME, is_active=False)

    _server_with_local(enabled=True)
    rows = {r.name: r for r in load_configured_backends(db)}

    assert rows[LOCAL_BACKEND_NAME].is_active is True
    assert rows["cluster"].is_active is True


def _local_run(db: Session, backend: ComputeBackendRow, status: RunStatus) -> Run:
    project = add_project(db, add_user(db))
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        backend_id=backend.id,
    )
    db.add(run)
    db.commit()
    return run


def test_fail_orphaned_runs_fails_only_active_runs_on_an_inactive_local_row(
    db: Session,
) -> None:
    retired = add_backend(db, LOCAL_BACKEND_NAME, is_active=False)
    live = add_backend(db, "local-live")
    orphan = _local_run(db, retired, RunStatus.RUNNING)
    silent = _local_run(db, retired, RunStatus.QUEUED)
    db.commit()
    finished = _local_run(db, retired, RunStatus.COMPLETED)
    elsewhere = _local_run(db, live, RunStatus.QUEUED)

    outcome = fail_orphaned_runs(db)

    # A worker can die after `create` and before it records RUNNING.
    assert set(outcome.stop_ids) == {orphan.id, silent.id}
    db.expire_all()
    assert orphan.status is RunStatus.FAILED
    assert orphan.status_reason == REASON_LOCAL_BACKEND_OFF
    assert finished.status is RunStatus.COMPLETED
    assert elsewhere.status is RunStatus.QUEUED
    assert silent.status is RunStatus.FAILED


def test_a_run_on_local_is_refused_and_the_default_is_the_file_backend_with_local_off(
    db: Session,
) -> None:
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    _server_with_local(enabled=True)
    load_configured_backends(db)
    _server_with_local(enabled=False)
    load_configured_backends(db)

    _set_access(db, "cluster", restricted=False)

    available = get_user_backends(add_user(db), db)

    with pytest.raises(ForbiddenError, match="access to the requested backend"):
        select_backend(available, name=LOCAL_BACKEND_NAME)
    assert select_backend(available).name == "cluster"


def test_fail_orphaned_runs_leaves_a_run_on_an_inactive_slurm_row(
    db: Session,
) -> None:
    retired = add_backend(db, "cluster", type_="slurm-ssh", is_active=False)
    run = _local_run(db, retired, RunStatus.RUNNING)

    outcome = fail_orphaned_runs(db)

    db.expire_all()
    assert run.status is RunStatus.RUNNING
    assert outcome.stop_ids == []


def test_fail_orphaned_runs_skips_an_unregistered_kind(db: Session) -> None:
    retired = add_backend(db, "gone", type_="removed-kind", is_active=False)
    run = _local_run(db, retired, RunStatus.RUNNING)

    outcome = fail_orphaned_runs(db)

    db.expire_all()
    assert run.status is RunStatus.RUNNING
    assert outcome.stop_ids == []
