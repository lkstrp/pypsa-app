"""The exec view: `exec_config` and `backend_infos`."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.services.assistant.exec_view import (
    backend_infos,
    exec_config,
)
from pypsa_app.backend.services.assistant.turn_types import BackendInfo
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.selection import default_workflow_url
from tests.support.settings import settings_override
from tests.support.users import admin_user


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


def test_exec_config_is_none_when_exec_is_inactive() -> None:
    settings_override(mode="server", runs={"exec_runtime": "disabled"})

    assert exec_config() is None


def test_exec_config_carries_the_five_settings_fields() -> None:
    settings_override(
        mode="server",
        runs={"exec_runtime": "unsafe-process"},
        agent={"exec_timeout": 77, "dryrun_timeout": 88},
    )

    config = exec_config()

    assert config is not None
    assert config.default_repo_url == default_workflow_url()
    assert config.python == settings.agent.exec_python
    assert config.timeout == 77
    assert config.output_cap == settings.agent.exec_output_cap
    assert config.dryrun_timeout == 88


def test_backend_infos_flags_the_default_backend(db: Session) -> None:
    db.add_all(
        [
            ComputeBackendRow(name="a-local", type="local"),
            ComputeBackendRow(name="b-cluster", type="slurm-ssh", is_default=True),
        ]
    )
    db.commit()

    infos = backend_infos(db, admin_user(db).id)

    assert infos == [
        BackendInfo(name="a-local", type="local", default=False),
        BackendInfo(name="b-cluster", type="slurm-ssh", default=True),
    ]


def test_backend_infos_is_empty_for_an_unknown_user(db: Session) -> None:
    db.add(ComputeBackendRow(name="a-local", type="local"))
    db.commit()
    assert backend_infos(db, uuid.uuid4()) == []
