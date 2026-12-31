"""The curated model catalogue, one `agent_models` row per enabled model.

The rows are the allowlist, and `agent.model_tiers` maps tiers to them. Reads never
touch the network, only `sync` fetches `/models`.
"""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentCatalogueState, AgentModel
from pypsa_app.backend.schemas.settings import (
    AgentBootstrapRefusal,
    AgentModelEntry,
    AgentModelsResponse,
)
from pypsa_app.backend.services.llm.probe import (
    Connection,
    FetchedModel,
    ProbeResult,
    list_endpoint_models,
    probe_model,
)
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.settings import settings

# A fetch's (models, error label, HTTP status), as `list_endpoint_models` returns.
EndpointFetch = tuple[list[FetchedModel] | None, str | None, int | None]


def _rows(db: Session) -> list[AgentModel]:
    """Every enabled row, by id."""
    return db.query(AgentModel).order_by(AgentModel.id).all()


def allowed_models(db: Session) -> list[str]:
    """Every enabled model id, sorted by id. Rows only."""
    return [row.id for row in _rows(db)]


def _apply_probe(row: AgentModel, result: ProbeResult) -> None:
    row.probe_status = "ok" if result.ok else "refused"
    row.probe_message = result.message
    row.probe_checked_at = result.checked_at


def _reprobe_mapped(db: Session, connection: Connection) -> None:
    """Probe each row a turn can run on, the mapped ones and the fallback."""
    all_rows = _rows(db)
    used = set(settings.agent.model_tiers.values()) | {row.id for row in all_rows[:1]}
    rows = [row for row in all_rows if row.id in used]
    for row in rows:
        _apply_probe(row, probe_model(connection, row.id))
    if rows:
        db.commit()


def _state_row(db: Session) -> AgentCatalogueState | None:
    return db.get(AgentCatalogueState, 1)


def _stored_refusal(db: Session) -> AgentBootstrapRefusal | None:
    row = _state_row(db)
    if (
        row is None
        or row.bootstrap_refusal_message is None
        or row.bootstrap_refusal_checked_at is None
    ):
        return None
    return AgentBootstrapRefusal(
        message=row.bootstrap_refusal_message,
        checked_at=row.bootstrap_refusal_checked_at,
    )


def _store_refusal(db: Session, refusal: AgentBootstrapRefusal | None) -> None:
    """Upsert the state row, flushing without a commit. None clears the refusal."""
    row = _state_row(db)
    if row is None:
        if refusal is None:
            return
        row = AgentCatalogueState(id=1)
        db.add(row)
    row.bootstrap_refusal_message = None if refusal is None else refusal.message
    row.bootstrap_refusal_checked_at = None if refusal is None else refusal.checked_at
    db.flush()


def reset_for_base_url(db: Session, old: str | None, new: str | None) -> bool:
    """Drop every curated model and the stored refusal when the base URL changed.

    A trailing slash alone is no change. Returns whether it reset. Flushes, never
    commits.
    """
    if (old or "").rstrip("/") == (new or "").rstrip("/"):
        return False
    db.query(AgentModel).delete()
    _store_refusal(db, None)
    db.flush()
    return True


def _bootstrap(
    db: Session, connection: Connection, fetched: list[FetchedModel] | None
) -> None:
    """Seed the first fetched id if it probes ok, only while the table is empty.

    Each tier-mapped id the endpoint lists is seeded alongside when it probes ok,
    so a tier map set before the catalogue exists works from the first turn.
    """
    if not fetched:
        return
    if db.query(AgentModel).first() is not None:
        return
    candidate = fetched[0][0]
    listed = {model_id for model_id, _ in fetched}
    mapped = sorted(
        {m for m in settings.agent.model_tiers.values() if m in listed} - {candidate}
    )
    result = probe_model(connection, candidate)
    mapped_results = [(m, probe_model(connection, m)) for m in mapped]
    try:
        if result.ok:
            row = AgentModel(id=candidate)
            _apply_probe(row, result)
            db.add(row)
            _store_refusal(db, None)
        else:
            if result.message is None:
                msg = "A refused probe must carry a message"
                raise RuntimeError(msg)
            _store_refusal(
                db,
                AgentBootstrapRefusal(
                    message=result.message, checked_at=result.checked_at
                ),
            )
        for model_id, mapped_result in mapped_results:
            if mapped_result.ok:
                mapped_row = AgentModel(id=model_id)
                _apply_probe(mapped_row, mapped_result)
                db.add(mapped_row)
        db.commit()
    except IntegrityError:
        db.rollback()


def _error_text(label: str | None, status: int | None) -> str:
    shown = str(status) if status is not None else label
    return f"Could not list models from the endpoint: {shown}"


def sync(
    db: Session, connection: Connection, *, fetch: EndpointFetch | None = None
) -> tuple[list[FetchedModel] | None, str | None]:
    """Re-probe the tier-mapped rows and bootstrap if empty, reusing `fetch`.

    Returns the fetched ids, or None with a client-facing error.
    """
    models, label, status = (
        fetch if fetch is not None else list_endpoint_models(connection)
    )
    _reprobe_mapped(db, connection)
    _bootstrap(db, connection, models)
    if models is None:
        return None, _error_text(label, status)
    return models, None


def _entry(
    row: AgentModel, *, context_length: int | None, available: bool
) -> AgentModelEntry:
    return AgentModelEntry(
        id=row.id,
        context_length=context_length,
        enabled=True,
        priced=prices.llm_price(row.id) is not None,
        available=available,
        probe_status=row.probe_status,
        probe_message=row.probe_message,
        probe_checked_at=row.probe_checked_at,
    )


def list_models(db: Session) -> AgentModelsResponse:
    """Return the curated rows and any stored refusal. No network call, no write."""
    return _view(db, None, None)


def refresh_models(db: Session, connection: Connection | None) -> AgentModelsResponse:
    """Sync with the endpoint and return its list merged with the curated rows."""
    if connection is None:
        return list_models(db)
    return _view(db, *sync(db, connection))


def _view(
    db: Session, fetched: list[FetchedModel] | None, error: str | None
) -> AgentModelsResponse:
    rows = {row.id: row for row in _rows(db)}
    table_empty = not rows
    entries: list[AgentModelEntry] = []
    if fetched is not None:
        for model_id, context_length in fetched:
            row = rows.pop(model_id, None)
            if row is not None:
                entries.append(
                    _entry(row, context_length=context_length, available=True)
                )
            else:
                entries.append(
                    AgentModelEntry(
                        id=model_id,
                        context_length=context_length,
                        enabled=False,
                        priced=prices.llm_price(model_id) is not None,
                        available=True,
                        probe_status=None,
                        probe_message=None,
                        probe_checked_at=None,
                    )
                )
        entries.extend(
            _entry(row, context_length=None, available=False) for row in rows.values()
        )
    else:
        entries = [
            _entry(row, context_length=None, available=True) for row in rows.values()
        ]

    refusal = _stored_refusal(db) if table_empty else None
    return AgentModelsResponse(models=entries, bootstrap_refusal=refusal, error=error)


def update_model(
    db: Session,
    connection: Connection | None,
    model_id: str,
    *,
    enabled: bool | None,
) -> AgentModelsResponse:
    """Apply one curation edit and return the catalogue view.

    Disabling a model a tier maps to, or the last enabled one, raises
    `UnprocessableError`. The first enabled row is probed. Never fetches the
    endpoint's list.
    """
    row = db.get(AgentModel, model_id)

    if enabled is True:
        if row is None:
            first = db.query(AgentModel).first() is None
            new_row = AgentModel(id=model_id)
            if first and connection is not None:
                _apply_probe(new_row, probe_model(connection, model_id))
            if first:
                _store_refusal(db, None)
            db.add(new_row)
            db.commit()
        # Already enabled, a no-op.
    elif enabled is False and row is not None:
        for tier, mapped in settings.agent.model_tiers.items():
            if mapped == model_id:
                msg = f"Remap tier {tier.value} before disabling this model"
                raise UnprocessableError(msg)
        if len(_rows(db)) == 1:
            msg = "Enable another model before disabling the last one"
            raise UnprocessableError(msg)
        db.delete(row)
        db.commit()

    return list_models(db)
