"""Unit tests for `runner._vm.spec.vm_spec`, the one sizing table."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from microsandbox import Action, DestGroup, Destination, Network

from runner._models import vm_headroom_mib
from runner._vm.mounts import guest_env, run_env, tool_env
from runner._vm.spec import public_network, vm_spec
from tests.support.fakes.sdk import fake_prepared_image

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner._vm import VmSettings

PUBLIC = public_network()


def test_public_network_allows_only_public_egress_and_fails_denied_connections() -> (
    None
):
    network = public_network()

    assert network.policy.default_egress == Action.DENY
    allowed = {
        rule.destination
        for rule in network.policy.rules
        if rule.action == Action.ALLOW and rule.port is None
    }
    assert allowed == {Destination.group(DestGroup.PUBLIC)}
    # A denied connection must fail, never get the SDK's own HTTP denial page,
    # which a `curl` probe would read as the address being reachable.
    assert network.http is not None
    assert network.http.deny_response is False


@pytest.mark.parametrize(
    ("job", "prefix", "sizing", "network", "env"),
    [
        pytest.param(
            "tool", "tool", (3, 1536, 3000), Network.none(), tool_env(), id="tool"
        ),
        pytest.param(
            "dryrun", "dryrun", (2, 768, 2500), PUBLIC, guest_env(), id="dryrun"
        ),
        pytest.param(
            "install", "install", (4, 6144, 4000), PUBLIC, guest_env(), id="install"
        ),
    ],
)
def test_job_class_rows(
    vm_settings: Callable[..., VmSettings],
    job: str,
    prefix: str,
    sizing: tuple[int, int, int],
    network: Network,
    env: dict[str, str],
) -> None:
    cpus, memory_mib, rootfs_mib = sizing
    settings = vm_settings(
        **{
            f"{prefix}_cpus": cpus,
            f"{prefix}_memory_mib": memory_mib,
            f"{prefix}_rootfs_mib": rootfs_mib,
        }
    )
    image = fake_prepared_image()

    spec = vm_spec(settings, job, image, max_vms=4)

    assert spec.image is image
    assert (spec.cpus, spec.memory_mib, spec.rootfs_mib) == sizing
    assert spec.network == network
    assert spec.env == env


def test_run_row(vm_settings: Callable[..., VmSettings]) -> None:
    settings = vm_settings(
        run_cpus=5,
        run_memory_mib=3072,
        run_rootfs_mib=9000,
        run_env={"GRB_LICENSE_FILE": "/lic"},
    )

    spec = vm_spec(settings, "run", fake_prepared_image(), max_vms=4)

    assert (spec.cpus, spec.memory_mib, spec.rootfs_mib) == (5, 3072, 9000)
    assert spec.network == PUBLIC
    assert spec.env == run_env(settings)
    assert spec.env["GRB_LICENSE_FILE"] == "/lic"


@pytest.mark.parametrize("max_vms", [1, 4])
def test_run_memory_resolves_from_max_vms_when_unset(
    monkeypatch: pytest.MonkeyPatch,
    vm_settings: Callable[..., VmSettings],
    max_vms: int,
) -> None:
    monkeypatch.setattr("runner._vm.settings.host_memory_mib", lambda: 65536)
    monkeypatch.setattr("runner._vm.settings.host_cpu_count", lambda: 8)
    settings = vm_settings(run_cpus=None, run_memory_mib=None)

    spec = vm_spec(settings, "run", fake_prepared_image(), max_vms=max_vms)

    assert spec.memory_mib == max(1024, 65536 - vm_headroom_mib(max_vms))
    assert spec.cpus == 7


def test_the_other_rows_ignore_max_vms(
    vm_settings: Callable[..., VmSettings],
) -> None:
    settings = vm_settings()
    image = fake_prepared_image()

    for job in ("tool", "dryrun", "install"):
        assert vm_spec(settings, job, image, max_vms=1) == vm_spec(
            settings, job, image, max_vms=9
        )
