"""HTTP-seam tests for the admin cache endpoints (Redis).

Same admin-authorization ladder as the other admin routers (401/403), pinned
here rather than re-derived. This module only needs 200 vs. 403/401 on each
route, not the full ladder every route already gets elsewhere.
"""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import UserRole
from tests.support.users import add_user, anonymous, authenticate_as


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


# --- GET /admin/cache/redis/stats ------------------------------------------


def test_redis_stats_unavailable_when_ping_fails(app: FastAPI, db: Session) -> None:
    class _DownCacheService:
        def ping(self) -> bool:
            return False

    cache_module.service.install(_DownCacheService())
    authenticate_as(app, add_user(db, role=UserRole.ADMIN))

    res = TestClient(app).get("/admin/cache/redis/stats")

    assert res.status_code == 200
    assert res.json()["available"] is False
    assert res.json()["total_keys"] == 0


# --- DELETE /admin/cache/redis ---------------------------------------------


def test_admin_clears_redis_cache(app: FastAPI, db: Session) -> None:
    class _StubCacheService:
        def clear_all_cache(self) -> int:
            return 7

    cache_module.service.install(_StubCacheService())

    res = TestClient(app).delete("/admin/cache/redis")

    assert res.status_code == 200
    assert res.json()["deleted_keys"] == 7


def test_clear_redis_cache_anonymous_is_401(app: FastAPI, db: Session) -> None:
    anonymous(app)

    res = TestClient(app).delete("/admin/cache/redis")

    assert res.status_code == 401


def test_clear_redis_cache_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete("/admin/cache/redis")

    assert res.status_code == 403


def test_clear_all_cache_keeps_zip_manifests() -> None:
    class _FakeRedis:
        def __init__(self) -> None:
            self.keys = {"filehost:zip:abc", "runs:1", "stats:x"}

        def scan_iter(self, match: str) -> list[str]:
            assert match == "*"
            return sorted(self.keys)

        def delete(self, key: str) -> None:
            self.keys.discard(key)

    service = object.__new__(cache_module.CacheService)
    service.redis_client = _FakeRedis()

    assert service.clear_all_cache() == 2
    assert service.redis_client.keys == {"filehost:zip:abc"}
