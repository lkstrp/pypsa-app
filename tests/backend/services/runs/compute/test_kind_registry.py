"""The backend-kind registry: what every kind declares and how unknown kinds resolve."""

import uuid

import pytest
from pydantic import BaseModel

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.services.runs.compute.kinds.base import (
    BackendKind,
    Caps,
    KindCause,
    MeterSpec,
    UsageSource,
)
from pypsa_app.backend.services.runs.compute.kinds.registry import (
    KINDS,
    file_kinds,
    kind_for,
    require_kind,
)
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend

METHODS = ("build", "meter", "sweep", "on_orphan", "classify_failure")


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_every_kind_declares_spec_caps_and_all_methods(kind: BackendKind) -> None:
    assert isinstance(kind.name, str)
    assert issubclass(kind.spec, BaseModel)
    assert isinstance(kind.caps, Caps)
    for method in METHODS:
        assert callable(getattr(kind, method))


def test_kind_names_are_the_registered_strings() -> None:
    assert [k.name for k in KINDS] == ["local", "slurm-ssh"]
    assert kind_for("local") is KINDS[0]
    assert kind_for("slurm-ssh") is KINDS[1]


def test_file_kinds_are_the_file_configured_ones() -> None:
    assert [k.name for k in file_kinds()] == ["slurm-ssh"]


def test_unknown_kind_gives_none_and_unavailable() -> None:
    assert kind_for("kubernetes") is None
    with pytest.raises(UnavailableError, match="kubernetes"):
        require_kind("kubernetes")


def test_resolve_backend_of_an_unknown_kind_raises_unavailable() -> None:
    row = ComputeBackendRow(name="x", type="kubernetes", is_active=True)

    with pytest.raises(UnavailableError, match="kubernetes"):
        resolve_backend(row, uuid.uuid4())


def test_base_defaults_are_no_ops() -> None:
    local = KINDS[0]
    row = ComputeBackendRow(name="local", type="local", is_active=True)

    assert isinstance(local.meter(row), MeterSpec)
    assert local.meter(row).usage_source is UsageSource.VM
    assert local.classify_failure("", None) == KindCause()


def test_slurm_reports_kill_and_verdict_lines_separately() -> None:
    from pypsa_app.backend.services.runs.cause import SchedulerVerdict

    verdict = SchedulerVerdict(
        job_id="7", state="OUT_OF_MEMORY", exit_code="0:125", reason=None
    )
    reading = kind_for("slurm-ssh").classify_failure(
        "step\nslurmstepd: error: Detected 1 oom_kill event\n", verdict
    )

    assert reading.kill_line == "slurmstepd: error: Detected 1 oom_kill event"
    assert reading.verdict_line == "Slurm job 7 ended OUT_OF_MEMORY (exit code 0:125)"
