"""The settings write service and the per-field view.

Every write builds the full settings model with the edit merged in, so every
validator runs before anything is stored.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError
from pydantic_core import to_jsonable_python
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.jobs import nudge
from pypsa_app.backend.jobs.nudge import JobNudge
from pypsa_app.backend.models import RuntimeSetting
from pypsa_app.backend.services.access import audit
from pypsa_app.backend.services.llm import catalogue
from pypsa_app.backend.settings import (
    CREDENTIAL_ENDPOINTS,
    FIELD_EDITABLE,
    FIELD_SCOPES,
    FIELDS,
    Editable,
    Settings,
    settings,
)

logger = logging.getLogger(__name__)

SETTINGS_RELOAD_SECONDS = 60

BASE_URL_FIELD = "agent.llm_base_url"
TIERS_FIELD = "agent.model_tiers"


def _reset_catalogue(db: Session, old: str | None, new: str | None) -> None:
    """Wipe the catalogue on a base URL change, and the stored tier map with it.

    The new endpoint may not list the mapped ids, and a map outside the catalogue
    refuses boot.
    """
    if catalogue.reset_for_base_url(db, old, new):
        row = db.get(RuntimeSetting, TIERS_FIELD)
        if row is not None:
            db.delete(row)
            db.flush()


def _check_model_tiers(db: Session, _old: Any, new: Mapping[Any, str]) -> None:
    """Refuse a tier map naming a model outside the catalogue."""
    allowed = set(catalogue.allowed_models(db))
    for tier, model in new.items():
        if model not in allowed:
            name = getattr(tier, "value", tier)
            raise _refusal(
                TIERS_FIELD,
                f"tier {name} maps to {model}, which is not in the catalogue",
            )


# Field listeners run inside the write transaction with the old and new values,
# in this order. One that raises rolls the whole write back.
_LISTENERS: Mapping[str, Callable[[Session, Any, Any], None]] = {
    BASE_URL_FIELD: _reset_catalogue,
    TIERS_FIELD: _check_model_tiers,
}


def _refusal(field: str, reason: str) -> UnprocessableError:
    """Return a refused settings write, worded `<field>: <reason>`."""
    return UnprocessableError(f"{field}: {reason}")


def unavailable(name: str) -> UnprocessableError:
    """Return the refusal for a name that is not an editable setting.

    Not editable in the running mode.
    """
    if name in FIELDS:
        return _refusal(name, f"not valid in {settings.mode} mode")
    return _refusal(name, "unknown setting")


@dataclass(frozen=True)
class WriteReport:
    """The class of each edited field, and the credentials the write removed.

    A credential is removed when its address changed and the edits set no new one.
    """

    changed: dict[str, Editable]
    cleared: tuple[str, ...] = ()


@dataclass(frozen=True)
class FieldView:
    name: str
    value: Any
    source: Literal["default", "env", "override"]
    default: Any
    editable: Editable
    scope: settings_module.Scope
    pinned: bool
    pinned_by: str | None
    pending_restart: bool
    label: str
    env_var: str
    category: str
    description: str
    control: settings_module.Control
    options: tuple[str, ...] | None
    nullable: bool
    secret: bool


@dataclass(frozen=True)
class StoredOverrides:
    """The stored rows: usable values, and why the others can not be used."""

    values: dict[str, Any]
    rejected: dict[str, str]


def _reject_moved_credentials(
    stored: StoredOverrides, sent_to: Mapping[str, str | None]
) -> None:
    """Reject each credential saved for an address other than the one in force.

    A write clears such a credential, but the environment can change the address
    without one.
    """
    for secret, endpoints in CREDENTIAL_ENDPOINTS.items():
        if secret not in stored.values:
            continue
        saved = json.loads(sent_to[secret] or "{}")
        if not all(
            settings_module.same_endpoint(
                saved.get(name), _resolved_value(name, stored.values)
            )
            for name in endpoints
        ):
            del stored.values[secret]
            stored.rejected[secret] = "saved for another address, enter it again"


def load_overrides(db: Session) -> StoredOverrides:
    """Return the stored overrides by field name, leniently.

    A missing table gives none, since `create_app` reads before migrating.
    """
    stored = StoredOverrides({}, {})
    sent_to = {}
    if not inspect(db.get_bind()).has_table(RuntimeSetting.__tablename__):
        return stored
    for row in db.query(RuntimeSetting).all():
        if row.key not in FIELD_EDITABLE:
            logger.warning("Skipping stored setting %s: unknown setting", row.key)
        elif FIELD_EDITABLE[row.key] == "boot":
            logger.warning("Skipping stored setting %s: a boot setting", row.key)
        else:
            try:
                value = json.loads(row.value)
            except ValueError:
                stored.rejected[row.key] = "not JSON"
                continue
            problem = settings_module.field_value_problem(row.key, value)
            if problem is not None:
                stored.rejected[row.key] = problem
                continue
            stored.values[row.key] = value
            sent_to[row.key] = row.sent_to
    _reject_moved_credentials(stored, sent_to)
    return stored


def reload(db: Session, *, at_boot: bool = False, repair: bool = False) -> Settings:
    """Rebuild the layered settings from the stored overrides and install them."""
    stored = load_overrides(db)
    return settings_module.install_layered(
        stored.values, at_boot=at_boot, rejected=stored.rejected, repair=repair
    )


def _refuse_edits(edits: Mapping[str, Any]) -> None:
    pinned = settings_module.pinned_fields()
    out_of_scope = settings_module.out_of_scope_fields(settings.mode)
    for name in edits:
        if name not in FIELD_EDITABLE or name in out_of_scope:
            raise unavailable(name)
        if FIELD_EDITABLE[name] == "boot":
            raise _refusal(name, "set only by the environment at startup")
        if name in pinned:
            source = settings_module.pinned_by(name) or name
            variable = settings_module.env_var(source)
            raise _refusal(
                name,
                f"pinned by the environment ({variable})"
                if source == name
                else f"locked while {variable} is set in the environment",
            )


def _validation_refusal(exc: ValidationError, edits: Mapping[str, Any]) -> Exception:
    """Name the edited field the first error points at, else the first edited one."""
    first = exc.errors()[0]
    dotted = ".".join(str(part) for part in first["loc"][:2])
    field = dotted if dotted in edits else next(iter(edits))
    return _refusal(field, first["msg"].removeprefix("Value error, "))


def _candidate(merged: Mapping[str, Any], edits: Mapping[str, Any]) -> Settings:
    """Return the settings the edits would give.

    Refused when they break registration.
    """
    try:
        candidate = settings_module.build_candidate(merged, edited=edits)
    except ValidationError as exc:
        raise _validation_refusal(exc, edits) from exc
    except settings_module.PendingRestartError as exc:
        field = next((f for f in exc.fields if f in edits), next(iter(edits)))
        raise _refusal(field, str(exc)) from exc
    problem = settings_module.registration_verification_problem(candidate)
    touched = settings_module.REGISTRATION_VERIFICATION_FIELDS.intersection(edits)
    if problem is not None and touched:
        raise _refusal(min(touched), problem)
    return candidate


def _resolved_value(name: str, stored: Mapping[str, Any]) -> Any:
    """Return the value the environment, the rows or the default give the field.

    The installed overrides can lag another replica's write, so they do not count.
    """
    if settings_module.field_source(name) == "env":
        return settings_module.value_of(settings_module.current(), name)
    if name in stored:
        return settings_module.field_value(name, stored[name])
    return settings_module.field_default(name, settings.mode)


def _moves(name: str, value: Any, stored: Mapping[str, Any]) -> bool:
    """Whether the edit gives this part of an address another value."""
    try:
        new = (
            settings_module.field_default(name, settings.mode)
            if value is None
            else settings_module.field_value(name, value)
        )
    except ValidationError:
        return False  # the candidate build refuses it
    return not settings_module.same_endpoint(_resolved_value(name, stored), new)


def _credentials_to_clear(
    db: Session, edits: Mapping[str, Any], stored: Mapping[str, Any]
) -> tuple[str, ...]:
    """Return the stored credentials whose address the edits change."""
    return tuple(
        secret
        for secret, endpoints in CREDENTIAL_ENDPOINTS.items()
        if secret not in edits
        and any(n in edits and _moves(n, edits[n], stored) for n in endpoints)
        and db.get(RuntimeSetting, secret) is not None
    )


def write(db: Session, edits: Mapping[str, Any], *, actor: str) -> WriteReport:
    """Validate and store the edits, then install them in this process.

    `None` in `edits` unsets the field. A changed address removes its stored
    credential in the same commit, unless the edits set one. A refused write stores
    nothing and raises `UnprocessableError`.
    """
    _refuse_edits(edits)
    changed = {name: FIELD_EDITABLE[name] for name in edits}
    merged = load_overrides(db).values
    old = {name: _resolved_value(name, merged) for name in edits}
    cleared = _credentials_to_clear(db, edits, merged)
    edits = {**edits, **dict.fromkeys(cleared)}
    for name, value in edits.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    candidate = _candidate(merged, edits)

    dumped = settings_module.flatten(candidate.model_dump(mode="json"))
    set_names = []
    for name, value in edits.items():
        default = to_jsonable_python(settings_module.field_default(name, settings.mode))
        row = db.get(RuntimeSetting, name)
        if value is None or dumped[name] == default:
            if row is not None:
                db.delete(row)
            continue
        set_names.append(name)
        if row is None:
            row = RuntimeSetting(key=name)
            db.add(row)
        row.value = json.dumps(dumped[name])
        row.updated_by = actor
        if name in CREDENTIAL_ENDPOINTS:
            row.sent_to = json.dumps({n: dumped[n] for n in CREDENTIAL_ENDPOINTS[name]})
    db.flush()
    try:
        for name, listener in _LISTENERS.items():
            if name in edits:
                listener(db, old[name], settings_module.value_of(candidate, name))
    except Exception:
        db.rollback()
        raise
    db.commit()
    for name in edits:
        audit.audit_settings_event(
            "settings.set" if name in set_names else "settings.unset",
            actor=actor,
            field=name,
            editable=FIELD_EDITABLE[name],
        )
    reload(db)
    _publish_change()
    return WriteReport(changed, cleared)


def unset(db: Session, name: str, *, actor: str) -> WriteReport:
    """Remove the stored override of one field.

    Also deletes a stored row whose key is no setting, which boot skips and
    nothing else clears.
    """
    if name not in FIELD_EDITABLE:
        row = db.get(RuntimeSetting, name)
        if row is None:
            raise unavailable(name)
        db.delete(row)
        db.commit()
        audit.audit_settings_event(
            "settings.unset", actor=actor, field=name, editable="unknown"
        )
        return WriteReport({})
    return write(db, {name: None}, actor=actor)


def drop_overruled_base_url(db: Session) -> None:
    """Drop a stored base URL the environment overrules, and the catalogue with it.

    The catalogue describes the stored endpoint, and no write announces the change.
    Removing the row makes this happen once, so later curation stays.
    """
    if settings_module.pinned_by(BASE_URL_FIELD) is None:
        return
    stored = load_overrides(db).values.get(BASE_URL_FIELD)
    effective = settings.agent.llm_base_url
    if stored is None or settings_module.same_endpoint(stored, effective):
        return
    # Only the replica that removes the row resets, a later one would wipe the new
    # catalogue.
    if not db.query(RuntimeSetting).filter_by(key=BASE_URL_FIELD).delete():
        db.rollback()
        return
    _reset_catalogue(db, stored, effective)
    db.commit()
    logger.warning(
        "Dropped the stored %s and its models, the environment sets another address",
        BASE_URL_FIELD,
    )
    reload(db)
    _publish_change()


def _publish_change() -> None:
    """Nudge the other processes to reload, over the jobs nudge transport."""
    nudge.current().publish_settings()


def _reload_fresh() -> None:
    with new_session() as db:
        reload(db)


async def watch(nudge: JobNudge, interval: float = SETTINGS_RELOAD_SECONDS) -> None:
    """Rebuild the settings on every nudge and at every interval, forever.

    A lost nudge or a missing Redis costs at most one interval. A failing reload
    logs and keeps the old model.
    """
    while True:
        await nudge.wait_settings(interval)
        try:
            await asyncio.to_thread(_reload_fresh)
        except Exception:
            logger.exception("Settings reload failed, keeping the current settings")


def _pending_restart(name: str, running: Any, pinned: frozenset[str]) -> bool:
    """Whether a fresh boot would use a value other than the running one."""
    if name in pinned:
        return False
    return bool(settings_module.next_boot_value(name, settings.mode) != running)


def _view_value(name: str) -> Any:
    """Return the value to show for a field.

    A cleared `restart` credential is gone from storage while the process still runs
    on it, so a credential outside the environment shows what the next boot uses.
    """
    if (
        name in settings_module.FIELD_SECRETS
        and FIELD_EDITABLE[name] == "restart"
        and settings_module.field_source(name) != "env"
    ):
        return settings_module.next_boot_value(name, settings.mode)
    return settings_module.configured_value(name)


def describe() -> list[FieldView]:
    """Every field in scope for the running mode, in schema order."""
    pinned = settings_module.pinned_fields()
    out_of_scope = settings_module.out_of_scope_fields(settings.mode)
    views = []
    for name, editable in FIELD_EDITABLE.items():
        if name in out_of_scope:
            continue
        source = settings_module.pinned_by(name) if name in pinned else None
        field = FIELDS[name].info
        control, options = settings_module.field_control(name)
        default = settings_module.field_default(name, settings.mode)
        views.append(
            FieldView(
                name=name,
                value=_view_value(name),
                source=settings_module.field_source(name),
                default=default,
                editable=editable,
                scope=FIELD_SCOPES[name],
                pinned=name in pinned,
                pinned_by=settings_module.env_var(source) if source else None,
                pending_restart=editable == "restart"
                and _pending_restart(
                    name,
                    settings_module.value_of(settings_module.current(), name),
                    pinned,
                ),
                label=settings_module.field_label(name),
                env_var=settings_module.env_var(name),
                category=settings_module.field_category(name),
                description=field.description or "",
                control=control,
                options=options,
                nullable=settings_module.field_nullable(name),
                secret=name in settings_module.FIELD_SECRETS,
            )
        )
    return views
