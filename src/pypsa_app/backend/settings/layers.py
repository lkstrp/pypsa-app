"""Layered settings: install, stored overrides and the process-wide proxy.

Settings build in layers: field defaults, then stored overrides for fields that
are not `boot` and not set by the environment, then the environment (process env
and `.env`) on top. No setting is env-only by mode. Fields are keyed by dotted
name, `<domain>.<field>`, and built as `Settings(**nest(...))`.
"""

import logging
from collections.abc import Mapping
from typing import Any, Literal, cast

from pydantic import ValidationError

from pypsa_app.backend.settings.common import env_var
from pypsa_app.backend.settings.meta import (
    FIELD_EDITABLE,
    FIELDS,
    explicit,
    field_default,
    flatten,
    nest,
    out_of_scope_fields,
    value_of,
)
from pypsa_app.backend.settings.model import Settings

logger = logging.getLogger(__name__)

_installed: Settings | None = None
# Fields set explicitly by the environment or a test override, which pin them.
_base: dict[str, Any] = {}
_overrides: dict[str, Any] = {}
_boot_restart: dict[str, Any] = {}


def _build(flat: Mapping[str, Any]) -> Settings:
    return Settings(**nest(flat))


def current() -> Settings:
    """Return the installed settings, built from the environment on first use."""
    if _installed is None:
        boot_base()
    return cast("Settings", _installed)


def install(instance: Settings) -> None:
    """Make this instance the process-wide settings, pinning its explicit fields."""
    global _installed, _base, _overrides, _boot_restart  # noqa: PLW0603
    _installed = instance
    _base = explicit(instance)
    _overrides = {}
    _boot_restart = {}


def boot_base() -> Settings:
    """Build the settings from process env and `.env` and install them."""
    instance = Settings()
    install(instance)
    return instance


# The fields `registration_verification_problem` reads.
REGISTRATION_VERIFICATION_FIELDS = frozenset(
    {"auth.registration_enabled", "auth.registration_verify_email", "auth.smtp_host"}
)


def registration_verification_problem(instance: Settings) -> str | None:
    """Why verified self-registration cannot send its links, None when it can.

    Not a model validator: SMTP may come from a stored override, so only the
    layered settings can tell.
    """
    if (
        instance.mode == "server"
        and instance.auth.registration_enabled
        and instance.auth.registration_verify_email
        and not instance.smtp_enabled
    ):
        enabled = env_var("auth.registration_enabled")
        verify = env_var("auth.registration_verify_email")
        return (
            f"{enabled} with {verify} requires {env_var('auth.smtp_host')} to be "
            f"set; configure SMTP or turn {verify} off"
        )
    return None


def _base_mode(base: Mapping[str, Any]) -> Literal["local", "server"]:
    default = FIELDS["mode"].info.get_default()
    return cast("Literal['local', 'server']", base.get("mode", default))


def _filter_overrides(
    overrides: Mapping[str, Any], base: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the overrides that may apply, warning for each dropped one."""
    out_of_scope = out_of_scope_fields(_base_mode(base))
    applied: dict[str, Any] = {}
    for name, value in overrides.items():
        if name not in FIELD_EDITABLE:
            reason = "unknown setting"
        elif FIELD_EDITABLE[name] == "boot":
            reason = "a boot setting, set it in the environment"
        elif name in base:
            reason = "pinned by the environment"
        elif name in out_of_scope:
            reason = f"not valid in {_base_mode(base)} mode"
        else:
            applied[name] = value
            continue
        logger.warning("Ignoring stored override %s: %s", name, reason)
    return applied


def _build_with(
    overrides: Mapping[str, Any],
    base: Mapping[str, Any],
    *,
    at_boot: bool,
) -> tuple[Settings, dict[str, Any]]:
    """Build over `base`, or over `base` alone when the overrides do not validate.

    Returns the model and the overrides it holds. Without overrides an invalid
    base raises.
    """
    applied = _filter_overrides(overrides, base)
    effective = dict(applied)
    if not at_boot:
        for name in applied:
            if FIELD_EDITABLE[name] == "restart":
                effective.pop(name)
        effective |= {k: v for k, v in _boot_restart.items() if k not in base}
    if not effective:
        return _build(base), applied
    try:
        return _build({**effective, **base}), applied
    except ValidationError as exc:
        logger.error("Stored settings overrides do not validate: %s", exc)  # noqa: TRY400
        raise _OverridesInvalidError from exc


class _OverridesInvalidError(Exception):
    """The stored overrides do not validate over the base."""


def _carry_runs_decision(instance: Settings, *, carried: bool) -> None:
    """Keep the installed runs decision on a rebuilt instance.

    Warn when the rebuild would have decided differently.
    """
    if instance.runs_enabled != carried:
        direction = "on" if instance.runs_enabled else "off"
        logger.warning(
            "Runs would switch %s with these settings; restart the server to apply it",
            direction,
        )
    instance._runs_enabled = carried  # noqa: SLF001


def install_layered(overrides: Mapping[str, Any], *, at_boot: bool) -> Settings:
    """Build defaults, then the overrides that may apply, then the base.

    Install the result.

    Unknown, `boot`, pinned and out-of-scope overrides are dropped with a warning.
    On a rebuild (`at_boot=False`) `restart` fields keep the values the process
    started with, and so does `runs_enabled`: the routes and the worker were set
    up for it, so a differing new decision only warns that a restart applies it.
    An override set that fails validation falls back to the base at boot and
    leaves the installed model in place on a rebuild.
    """
    global _installed, _overrides, _boot_restart  # noqa: PLW0603
    try:
        instance, applied = _build_with(overrides, _base, at_boot=at_boot)
    except _OverridesInvalidError:
        if not at_boot:
            return current()
        instance, applied = _build(_base), {}
    if not at_boot:
        _carry_runs_decision(instance, carried=current().runs_enabled)
    _installed = instance
    _overrides = applied
    if at_boot:
        _boot_restart = {
            k: v for k, v in applied.items() if FIELD_EDITABLE[k] == "restart"
        }
        problem = registration_verification_problem(instance)
        if problem is not None:
            logger.error("Self-registration is refused until fixed: %s", problem)
    return instance


def install_overrides(**values: object) -> Settings:
    """Pin the values on top of the current base and rebuild.

    The kwargs take the nested form (`mode=`, `<domain>={field: value}`) and count
    as set by the environment. A validation error propagates and leaves the
    installed settings untouched.
    """
    global _installed, _base, _overrides  # noqa: PLW0603
    current()
    new_base = _base | flatten(values)
    instance = _build(new_base)
    if _overrides or _boot_restart:
        try:
            instance, applied = _build_with(_overrides, new_base, at_boot=False)
        except _OverridesInvalidError:
            applied = {}
        _overrides = applied
    _base = new_base
    _installed = instance
    return instance


def build_candidate(overrides: Mapping[str, Any]) -> Settings:
    """Build with every override, `restart` included, and install nothing.

    A `ValidationError` propagates.
    """
    return _build(dict(overrides) | _base)


def pinned_fields() -> frozenset[str]:
    """Return the fields the environment sets, whose overrides are ignored."""
    return frozenset(k for k in _base if FIELD_EDITABLE.get(k) != "boot")


def field_source(name: str) -> Literal["default", "env", "override"]:
    """Where the field's effective value comes from."""
    current()
    if name in _base:
        return "env"
    if name in _overrides:
        return "override"
    return "default"


def configured_value(name: str) -> Any:
    """Return the value stored or in force.

    It differs from the installed one only for a `restart` override written after boot.
    """
    current()
    if name in _overrides:
        return _overrides[name]
    return value_of(current(), name)


def next_boot_value(name: str, mode: str) -> Any:
    """Return the value a fresh boot would use, the stored override else the default."""
    current()
    if name in _overrides:
        return _overrides[name]
    return field_default(name, mode)


class _SettingsProxy:
    """Forwards attribute access to the installed settings."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        return getattr(current(), name)


settings = cast("Settings", _SettingsProxy())
