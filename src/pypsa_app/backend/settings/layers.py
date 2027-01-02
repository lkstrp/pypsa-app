"""Layered settings: install, stored overrides and the process-wide proxy.

Settings build in layers: field defaults, then stored overrides for fields that
are not `boot` and not set by the environment, then the environment (process env
and the env file `PYPSA_APP_ENV_FILE` names) on top. No setting is env-only by
mode. Fields are keyed by dotted name, `<domain>.<field>`, and built as
`Settings(**nest(...))`.
"""

import logging
from collections.abc import Collection, Mapping
from types import MappingProxyType
from typing import Any, Literal, cast

from pydantic import ValidationError

from pypsa_app.backend.settings.common import SettingsConflict, env_var
from pypsa_app.backend.settings.meta import (
    CREDENTIAL_ENDPOINTS,
    FIELD_EDITABLE,
    FIELD_RESTRICTS,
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
_dropped: dict[str, str] = {}
# Set by a repairing boot, so that later rebuilds in that process repair too.
_repair = False


class StoredSettingsRefusedError(RuntimeError):
    """A stored restriction, or a clash no value can be dropped from, stops the build.

    Dropping it would fall back to a default that may let in more than was meant.
    """


class PendingRestartError(Exception):
    """The settings hold at the next boot but not in the running process."""

    def __init__(self, fields: tuple[str, ...]) -> None:
        super().__init__("takes effect after a restart, restart first")
        self.fields = fields


def _build(flat: Mapping[str, Any]) -> Settings:
    """Build over the base, which already holds what the named env file set.

    The file is not read again, so it may be gone by now.
    """
    return Settings(_env_file=(), **nest(flat))


def current() -> Settings:
    """Return the installed settings, built from the environment on first use."""
    if _installed is None:
        boot_base()
    return cast("Settings", _installed)


def install(instance: Settings) -> None:
    """Make this instance the process-wide settings, pinning its explicit fields."""
    global _installed, _base, _overrides, _boot_restart  # noqa: PLW0603
    global _dropped, _repair  # noqa: PLW0603
    _installed = instance
    _base = explicit(instance)
    _overrides = {}
    _boot_restart = {}
    _dropped = {}
    _repair = False


def boot_base() -> Settings:
    """Build the settings from process env and the named env file and install them."""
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


def _pinned_by(name: str, base: Mapping[str, Any]) -> str | None:
    """Return the field of `base` that pins `name`, itself or its credential."""
    if name in base:
        return name
    for secret, endpoints in CREDENTIAL_ENDPOINTS.items():
        if name in endpoints and str(base.get(secret) or "").strip():
            return secret
    return None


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
        elif (secret := _pinned_by(name, base)) is not None:
            reason = f"locked while {env_var(secret)} is set in the environment"
        else:
            applied[name] = value
            continue
        logger.warning("Ignoring stored override %s: %s", name, reason)
    return applied


def _conflict(exc: ValidationError) -> tuple[str, tuple[str, ...]]:
    """Return the first error's message and the fields it names, if any.

    The message is pydantic's, never its string form, which quotes the input.
    """
    error = exc.errors()[0]
    cause = error.get("ctx", {}).get("error")
    if isinstance(cause, SettingsConflict):
        return str(cause), cause.fields
    return error["msg"], ()


def _refusal(fields: Collection[str], reason: str) -> StoredSettingsRefusedError:
    names = ", ".join(sorted(fields))
    variables = ", ".join(env_var(name) for name in sorted(fields))
    commands = ", ".join(
        f"`pypsa-app manage settings unset {name}`" for name in sorted(fields)
    )
    return StoredSettingsRefusedError(
        f"Refusing the stored settings {names}: {reason}. Set {variables} in the "
        f"environment, or run {commands}."
    )


def _at_boot_values(
    overrides: Mapping[str, Any], base: Mapping[str, Any]
) -> dict[str, Any]:
    """Return what the running process would use: `restart` fields as booted."""
    live = {k: v for k, v in overrides.items() if FIELD_EDITABLE[k] != "restart"}
    return live | {
        k: v for k, v in _boot_restart.items() if _pinned_by(k, base) is None
    }


def _drop_invalid(
    effective: dict[str, Any],
    base: Mapping[str, Any],
    *,
    at_boot: bool,
    dropped: dict[str, str],
    repair: bool,
) -> Settings:
    """Build, moving values from `effective` to `dropped` until the model holds."""
    while True:
        if not effective:
            return _build(base)
        try:
            return _build({**effective, **base})
        except ValidationError as exc:
            reason, fields = _conflict(exc)
        # A rebuild cannot change a `restart` field, so it cannot drop one.
        culprit = next(
            (
                f
                for f in fields
                if f in effective and (at_boot or FIELD_EDITABLE[f] != "restart")
            ),
            None,
        )
        if culprit is None and not dropped:
            _build(base)  # the environment's own error propagates as it is
        if not repair and (not fields or FIELD_RESTRICTS.intersection(fields)):
            raise _refusal([f for f in fields if f in effective] or effective, reason)
        if culprit is not None:
            del effective[culprit]
            dropped[culprit] = reason
        elif repair:
            dropped |= dict.fromkeys(effective, reason)
            effective.clear()
        else:
            raise _refusal(effective, reason)


def _next_boot_drops(
    applied: Mapping[str, Any],
    base: Mapping[str, Any],
    rejected: Mapping[str, str],
    *,
    repair: bool,
) -> dict[str, str]:
    """Return the `restart` values the next boot would leave out, with reasons.

    A rebuild runs on the booted values, so it cannot find them by building.
    """
    dropped = dict(rejected)
    try:
        _drop_invalid(dict(applied), base, at_boot=True, dropped=dropped, repair=repair)
    except StoredSettingsRefusedError:
        return {}  # that boot refuses, so it drops nothing
    return {k: v for k, v in dropped.items() if FIELD_EDITABLE[k] == "restart"}


def _build_with(
    overrides: Mapping[str, Any],
    base: Mapping[str, Any],
    *,
    at_boot: bool,
    rejected: Mapping[str, str],
    repair: bool,
) -> tuple[Settings, dict[str, Any], dict[str, str]]:
    """Build over `base`, leaving out the stored values that are invalid.

    Returns the model, the overrides it holds and the dropped fields with their
    reasons. Raises `StoredSettingsRefusedError` where dropping is not safe.
    Without overrides an invalid base raises.
    """
    applied = _filter_overrides(overrides, base)
    # Filtered like the values, so that an environment pin gets past a bad row.
    dropped = _filter_overrides(rejected, base)
    restricted = FIELD_RESTRICTS.intersection(dropped)
    if restricted and not repair:
        reason = "; ".join(f"{name}: {dropped[name]}" for name in sorted(restricted))
        raise _refusal(restricted, reason)
    effective = dict(applied) if at_boot else _at_boot_values(applied, base)
    if not at_boot:
        dropped |= _next_boot_drops(applied, base, dropped, repair=repair)
    try:
        instance = _drop_invalid(
            effective, base, at_boot=at_boot, dropped=dropped, repair=repair
        )
    finally:
        # A refusal may follow from a value dropped before it, so name those too.
        for name, reason in dropped.items():
            logger.error("Dropping stored setting %s: %s", name, reason)
    for name in dropped:
        applied.pop(name, None)
    return instance, applied, dropped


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


def install_layered(
    overrides: Mapping[str, Any],
    *,
    at_boot: bool,
    rejected: Mapping[str, str] | None = None,
    repair: bool = False,
) -> Settings:
    """Build defaults, the overrides that may apply and the base, and install it.

    Unknown, `boot`, pinned and out-of-scope overrides are dropped with a warning.
    Invalid ones, `rejected` among them, are dropped one by one and listed by
    `dropped_overrides`. When that is not safe, boot raises
    `StoredSettingsRefusedError` and a rebuild keeps the installed model.
    `repair` drops restrictions too, for the commands that fix the stored rows.
    On a rebuild (`at_boot=False`) `restart` fields keep the values the process
    started with, and so does `runs_enabled`, because the health probe's kinds and
    the worker process's backend sync were set from it at boot.
    """
    global _installed, _overrides, _boot_restart  # noqa: PLW0603
    global _dropped, _repair  # noqa: PLW0603
    repair = repair or (_repair and not at_boot)
    try:
        instance, applied, dropped = _build_with(
            overrides,
            _base,
            at_boot=at_boot,
            rejected=rejected or {},
            repair=repair,
        )
    except StoredSettingsRefusedError as exc:
        if at_boot:
            raise
        logger.error("Keeping the installed settings. %s", exc)  # noqa: TRY400
        return current()
    if not at_boot:
        _carry_runs_decision(instance, carried=current().runs_enabled)
    _installed = instance
    _overrides = applied
    _dropped = dropped
    if at_boot:
        _repair = repair
        _boot_restart = {
            k: v for k, v in applied.items() if FIELD_EDITABLE[k] == "restart"
        }
        problem = registration_verification_problem(instance)
        if problem is not None:
            logger.error("Self-registration is refused until fixed: %s", problem)
    return instance


def dropped_overrides() -> Mapping[str, str]:
    """Return the stored values the last build left out as invalid, with reasons."""
    return MappingProxyType(_dropped)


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
            instance, applied, _ = _build_with(
                _overrides, new_base, at_boot=False, rejected={}, repair=_repair
            )
        except StoredSettingsRefusedError:
            applied = {}
        _overrides = applied
    _base = new_base
    _installed = instance
    return instance


def build_candidate(
    overrides: Mapping[str, Any], *, edited: Collection[str] = ()
) -> Settings:
    """Build with every override, `restart` included, and install nothing.

    A clash that names only stored fields outside `edited` leaves those out, so an
    old bad row does not block other edits. Any other `ValidationError`
    propagates. With edits, the settings the running process would get must hold
    too, else `PendingRestartError`; a repairing command runs nothing.
    """
    kept = {k: v for k, v in overrides.items() if _pinned_by(k, _base) is None}
    while True:
        try:
            candidate = _build(kept | _base)
            break
        except ValidationError as exc:
            _, fields = _conflict(exc)
            stale = [f for f in fields if f in kept]
            if not stale or set(fields).intersection(edited):
                raise
            del kept[stale[0]]
    if edited and not _repair:
        try:
            _build(_at_boot_values(_filter_overrides(kept, _base), _base) | _base)
        except ValidationError as exc:
            raise PendingRestartError(_conflict(exc)[1]) from exc
    return candidate


def pinned_fields() -> frozenset[str]:
    """Return the fields the environment sets or locks, whose overrides are ignored."""
    return frozenset(
        k for k, v in FIELD_EDITABLE.items() if v != "boot" and pinned_by(k) is not None
    )


def pinned_by(name: str) -> str | None:
    """Return the field whose environment value pins `name`, None when unpinned.

    That is the field itself, or the credential that is sent to it.
    """
    return _pinned_by(name, _base)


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
