"""The bootstrap payload the frontend branches on."""

from typing import Literal

import pypsa
from sqlalchemy.orm import Session

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.models import User, UserStatus
from pypsa_app.backend.schemas.version import (
    AuthCapabilities,
    SharingCapabilities,
    VersionResponse,
)
from pypsa_app.backend.services.access.policy import is_admin
from pypsa_app.backend.services.accounts.auth import (
    login_capable_user_exists,
    password_login_enabled,
)
from pypsa_app.backend.services.assistant.node_models import node_models
from pypsa_app.backend.services.llm import agent_capability, allowed_models
from pypsa_app.backend.services.runs.exec_host import in_process_pixi_missing
from pypsa_app.backend.settings import current, settings


def _auth_capabilities(db: Session) -> AuthCapabilities:
    """Report the auth surface. The user table is only read when auth is on."""
    if not settings.auth_enabled:
        return AuthCapabilities(
            enabled=False,
            registration_enabled=False,
            registration_approval=False,
            registration_verify_email=False,
            setup_required=False,
            password_login_enabled=True,
            oidc_enabled=False,
            oidc_provider_name=None,
        )
    pw_login_enabled = password_login_enabled()
    return AuthCapabilities(
        enabled=True,
        registration_enabled=settings.auth.registration_enabled,
        registration_approval=settings.auth.registration_approval,
        registration_verify_email=settings.auth.registration_verify_email,
        # An OIDC-only instance skips /setup, unless password login is on with no users.
        setup_required=pw_login_enabled and not login_capable_user_exists(db),
        password_login_enabled=pw_login_enabled,
        oidc_enabled=settings.oidc_enabled,
        oidc_provider_name=settings.auth.oidc_provider_name
        if settings.oidc_enabled
        else None,
    )


def _sharing_capabilities() -> SharingCapabilities:
    """Both false in local mode, the two settings in server mode."""
    if not settings.auth_enabled:
        return SharingCapabilities(instance_visible=False, member_lookup=False)
    return SharingCapabilities(
        instance_visible=settings.auth.sharing_instance_visible_enabled,
        member_lookup=settings.auth.sharing_member_lookup_enabled,
    )


def _admin_surface(
    user: User | None,
) -> Literal["admin_page", "settings_page"] | None:
    """Name the page where the user configures the instance, None when they may not.

    The admin page exists only while auth is on, which also mounts its router.
    """
    if user is None or user.status != UserStatus.ACTIVE or not is_admin(user):
        return None
    return "admin_page" if settings.auth_enabled else "settings_page"


def version_response(db: Session, user: User | None = None) -> VersionResponse:
    """Versions, mode, feature flags and capabilities of this instance.

    The model catalogue is empty unless auth is off or the user is active.
    """
    catalogue = not settings.auth_enabled or (
        user is not None and user.status == UserStatus.ACTIVE
    )
    agent = agent_capability(db)
    surface = _admin_surface(user)
    return VersionResponse(
        version=__version__,
        pypsa_version=pypsa.__version__,
        mode=settings.mode,
        currency=current().billing.currency,
        auth_enabled=settings.auth_enabled,
        runs_enabled=settings.runs_enabled,
        exec_enabled=settings.exec_active,
        agent=agent.state,
        node_models=node_models(db, {}) if catalogue else {},
        agent_models=allowed_models(db) if catalogue else [],
        auth=_auth_capabilities(db),
        sharing=_sharing_capabilities(),
        local_files=settings.local_files_enabled,
        feedback_enabled=settings.feedback_enabled,
        model_management=surface,
        instance_settings=surface,
        pixi_available=not in_process_pixi_missing(settings),
        billing=settings.billing.enabled,
        map_style_url=settings.app.map_style_url,
        map_style_url_dark=settings.app.map_style_url_dark,
    )
