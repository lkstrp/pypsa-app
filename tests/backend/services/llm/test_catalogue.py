"""The catalogue's bootstrap refusal row and the base URL reset."""

from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentCatalogueState, AgentModel
from pypsa_app.backend.schemas.settings import AgentBootstrapRefusal
from pypsa_app.backend.services.llm import catalogue
from tests.support.settings import settings_override


def _refusal() -> AgentBootstrapRefusal:
    return AgentBootstrapRefusal(
        message="no access",
        checked_at=datetime(2026, 1, 2, 3, 4, 5),  # noqa: DTZ001
    )


def test_a_stored_refusal_round_trips_through_the_state_row(db: Session) -> None:
    assert catalogue._stored_refusal(db) is None

    catalogue._store_refusal(db, _refusal())
    db.commit()
    assert catalogue._stored_refusal(db) == _refusal()
    row = db.get(AgentCatalogueState, 1)
    assert row is not None
    assert row.bootstrap_refusal_message == "no access"

    catalogue._store_refusal(db, None)
    db.commit()
    assert catalogue._stored_refusal(db) is None
    db.refresh(row)
    assert row.bootstrap_refusal_message is None
    assert row.bootstrap_refusal_checked_at is None


def test_reset_for_base_url_wipes_models_and_the_refusal_on_a_change(
    db: Session,
) -> None:
    db.add(AgentModel(id="m1"))
    catalogue._store_refusal(db, _refusal())
    db.commit()

    catalogue.reset_for_base_url(db, "http://a/v1", "http://b/v1")
    db.commit()

    assert db.query(AgentModel).count() == 0
    assert catalogue._stored_refusal(db) is None


def test_reset_for_base_url_ignores_a_trailing_slash_difference(db: Session) -> None:
    db.add(AgentModel(id="m1"))
    catalogue._store_refusal(db, _refusal())
    db.commit()

    catalogue.reset_for_base_url(db, "http://a/v1/", "http://a/v1")
    db.commit()

    assert db.query(AgentModel).count() == 1
    assert catalogue._stored_refusal(db) == _refusal()


def test_allowed_models_are_sorted_by_id(db: Session) -> None:
    db.add_all([AgentModel(id="b"), AgentModel(id="a")])
    db.commit()

    assert catalogue.allowed_models(db) == ["a", "b"]


def test_disabling_a_model_a_tier_maps_to_is_refused(db: Session) -> None:
    db.add_all([AgentModel(id="a"), AgentModel(id="b")])
    db.commit()
    settings_override(agent={"model_tiers": {"fast": "a"}})

    with pytest.raises(UnprocessableError, match="Remap tier fast"):
        catalogue.update_model(db, None, "a", enabled=False)
    catalogue.update_model(db, None, "b", enabled=False)

    assert catalogue.allowed_models(db) == ["a"]


def test_disabling_the_last_model_is_refused(db: Session) -> None:
    db.add(AgentModel(id="a"))
    db.commit()

    with pytest.raises(UnprocessableError, match="last one"):
        catalogue.update_model(db, None, "a", enabled=False)

    assert catalogue.allowed_models(db) == ["a"]
