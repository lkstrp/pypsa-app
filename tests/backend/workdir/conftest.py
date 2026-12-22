import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Project, User


@pytest.fixture(params=["store_env", "registered_env"])
def either_env(
    request: pytest.FixtureRequest,
    db_engine: Engine,  # keeps the engine legs in the closure
) -> tuple[Session, User, Project]:
    """A project in the store and a project registered on its own directory."""
    return request.getfixturevalue(request.param)
