"""`version_response`: the bootstrap payload on both modes."""

from pathlib import Path

import pypsa
import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.models import User, UserStatus
from pypsa_app.backend.services.version import version_response
from tests.support.agent_llm import seed_agent_models
from tests.support.pixi import write_fake_pixi
from tests.support.settings import EXEC_HOST_SETTINGS, settings_override

_ACTIVE = User(username="member", status=UserStatus.ACTIVE)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_mode_reports_version_mode_and_closed_capabilities(db: Session) -> None:
    response = version_response(db)

    assert response.version == __version__
    assert response.pypsa_version == pypsa.__version__
    assert response.mode == "local"
    assert response.runs_enabled is True
    assert response.auth_enabled is False
    assert response.auth.enabled is False
    assert response.auth.password_login_enabled is True
    assert response.auth.setup_required is False
    assert response.sharing.instance_visible is False
    assert response.sharing.member_lookup is False
    assert response.agent == "unconfigured"
    assert response.agent_models == []
    assert response.node_models == {}


def test_server_mode_reports_auth_and_sharing_settings(db: Session) -> None:
    settings_override(
        mode="server",
        auth={
            "sharing_instance_visible_enabled": True,
            "sharing_member_lookup_enabled": False,
        },
    )
    seed_agent_models(db, "m1")

    response = version_response(db, _ACTIVE)

    assert response.mode == "server"
    assert response.auth_enabled is True
    assert response.auth.enabled is True
    assert response.sharing.instance_visible is True
    assert response.sharing.member_lookup is False
    assert response.agent == "ready"
    assert response.agent_models == ["m1"]
    assert response.node_models == dict.fromkeys(
        (
            "bundle_review",
            "chat",
            "diagnosis",
            "study_bundle",
            "study_change",
            "study_results",
            "study_scope",
        ),
        "m1",
    )


@pytest.mark.parametrize(
    ("runtime", "enabled"),
    [("disabled", False), ("unsafe-process", True), ("microvm", True)],
)
def test_exec_enabled_follows_the_runtime(
    db: Session, runtime: str, *, enabled: bool
) -> None:
    settings_override(
        mode="server",
        runs={**EXEC_HOST_SETTINGS["runs"], "exec_runtime": runtime},
    )

    assert version_response(db).exec_enabled is enabled


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_exec_is_always_enabled_in_local_mode(db: Session) -> None:
    assert version_response(db).exec_enabled is True


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_pixi_available_follows_pixi_path(db: Session, tmp_path: Path) -> None:
    settings_override(mode="local", runs={"pixi_path": str(write_fake_pixi(tmp_path))})
    assert version_response(db).pixi_available is True

    settings_override(mode="local", runs={"pixi_path": str(tmp_path / "no-pixi")})
    assert version_response(db).pixi_available is False


def test_billing_follows_the_setting(db: Session) -> None:
    settings_override(mode="server", billing={"enabled": False})
    assert version_response(db).billing is False

    settings_override(mode="server", billing={"enabled": True})
    assert version_response(db).billing is True


def test_agent_models_lists_the_whole_catalogue(db: Session) -> None:
    seed_agent_models(db, "m2", "m1")

    response = version_response(db, _ACTIVE)

    assert response.agent_models == ["m1", "m2"]
    assert response.node_models["chat"] == "m1"


@pytest.mark.parametrize(
    "status", [None, UserStatus.PENDING, UserStatus.DISABLED], ids=str
)
def test_the_model_catalogue_is_hidden_from_all_but_active_users(
    db: Session, status: UserStatus | None
) -> None:
    settings_override(mode="server")
    seed_agent_models(db, "m1")
    user = None if status is None else User(username="u", status=status)

    response = version_response(db, user)

    assert response.node_models == {}
    assert response.agent_models == []
    assert response.agent == "ready"


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_mode_shows_the_model_catalogue_without_a_user(db: Session) -> None:
    seed_agent_models(db, "m1")

    response = version_response(db)

    assert response.agent_models == ["m1"]
    assert response.node_models["chat"] == "m1"
