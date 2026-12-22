from collections.abc import Iterator

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket

NAME = "store"


@pytest.fixture
def bucket() -> Iterator[Bucket]:
    """A bucket client over a fresh moto bucket."""
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=NAME)
        yield Bucket(
            endpoint=None,
            name=NAME,
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )
