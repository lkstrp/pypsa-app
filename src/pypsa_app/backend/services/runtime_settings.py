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
    FIELD_EDITABLE,
    FIELD_SCOPES,
    FIELDS,
    Editable,
    Settings,
    settings,
)

logger = logging.getLogger(__name__)

SETTINGS_RELOAD_SECONDS = 60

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
    "agent.llm_base_url": _reset_catalogue,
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
    """The class of each written field."""

    changed: dict[str, Editable]


@dataclass(frozen=True)
class FieldView:
    name: str
    value: Any
    source: Literal["default", "env", "override"]
    default: Any
    editable: Editable
    scope: settings_module.Scope
    pinned: bool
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


def load_overrides(db: Session) -> StoredOverrides:
    """Return the stored overrides by field name, leniently.

    A missing table gives none, since `create_app` reads before migrating.
    """
    stored = StoredOverrides({}, {})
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
            raise _refusal(
                name, f"pinned by the environment ({settings_module.env_var(name)})"
            )


def _validation_refusal(exc: ValidationError, edits: Mapping[str, Any]) -> Exception:
    """Name the edited field the first error points at, else the first edited one."""
    first = exc.errors()[0]
    dotted = ".".join(str(part) for part in first["loc"][:2])
    field = dotted if dotted in edits else next(iter(edits))
    return _refusal(field, first["msg"])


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


def write(db: Session, edits: Mapping[str, Any], *, actor: str) -> WriteReport:
    """Validate and store the edits, then install them in this process.

    `None` in `edits` unsets the field. A refused write stores nothing and raises
    `UnprocessableError`.
    """
    _refuse_edits(edits)
    merged = load_overrides(db).values
    for name, value in edits.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    candidate = _candidate(merged, edits)

    dumped = settings_module.flatten(candidate.model_dump(mode="json"))
    old = {name: settings_module.configured_value(name) for name in edits}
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
            db.add(
                RuntimeSetting(
                    key=name, value=json.dumps(dumped[name]), updated_by=actor
                )
            )
        else:
            row.value = json.dumps(dumped[name])
            row.updated_by = actor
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
    return WriteReport({name: FIELD_EDITABLE[name] for name in edits})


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


def describe() -> list[FieldView]:
    """Every field in scope for the running mode, in schema order."""
    pinned = settings_module.pinned_fields()
    out_of_scope = settings_module.out_of_scope_fields(settings.mode)
    views = []
    for name, editable in FIELD_EDITABLE.items():
        if name in out_of_scope:
            continue
        field = FIELDS[name].info
        control, options = settings_module.field_control(name)
        default = settings_module.field_default(name, settings.mode)
        views.append(
            FieldView(
                name=name,
                value=settings_module.configured_value(name),
                source=settings_module.field_source(name),
                default=default,
                editable=editable,
                scope=FIELD_SCOPES[name],
                pinned=name in pinned,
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
