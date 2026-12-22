"""Fixtures shared by the store route tests: the store router over a moto bucket."""

from collections.abc import Iterator

import boto3
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from moto import mock_aws
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.store import router as store_router
from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.bucket.client import Bucket
from tests.backend.api.routes.store.helpers import NAME


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((store_router, "/store"),)


@pytest.fixture
def db(engine_db: Session) -> Session:
    return engine_db


@pytest.fixture
def bkt() -> Iterator[Bucket]:
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=NAME)
        b = Bucket(
            endpoint=None,
            name=NAME,
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )
        bucket_client.install(b)
        yield b


@pytest.fixture
def client(app: FastAPI, bkt: Bucket) -> TestClient:
    return TestClient(app, follow_redirects=False)
