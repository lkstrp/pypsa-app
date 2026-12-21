"""`HubMirror`: the identity mirror of a run that executes at the hub."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.runs.compute.mirror import HubMirror

WORKDIR = "/srv/work/run1"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("results/out.nc", "results/out.nc"),
        ("../other/x", None),
        ("/etc/passwd", None),
    ],
    ids=["inside", "dotdot", "abs"],
)
async def test_workdir_relative_is_relative_to_the_workdir_or_refused(
    path: str, expected: str | None
) -> None:
    assert await HubMirror().workdir_relative(WORKDIR, path) == expected


async def test_workdir_relative_rejects_a_relative_workdir() -> None:
    with pytest.raises(UnprocessableError):
        await HubMirror().workdir_relative("rel/dir", "x")


def test_hub_mirror_shares_storage() -> None:
    assert HubMirror().shares_storage is True
