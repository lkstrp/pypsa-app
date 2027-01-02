"""`SiteTransfer`: how a run's files reach a cluster and its results come back."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from runner import _control as control
from runner._transports.ssh import DEFAULT_RUN_TIMEOUT

if TYPE_CHECKING:
    from runner._models import JobCreate
    from runner._rsync_transfer import Fetched
    from runner._transports.ssh import SshSession

__all__ = [
    "BucketTransfer",
    "DeliveryAnswer",
    "DeliveryState",
    "Site",
    "SiteTransfer",
]

DeliveryState = Literal["delivered", "pending", "none"]
type DeliveryAnswer = DeliveryState | Fetched
"""Where a run's results stand, or what was fetched and is still to be applied."""

# Propose walks the tree, then the script caps deliver at its own limit.
_DELIVER_TIMEOUT = 3600.0
# Leaves propose 300 seconds, so a late script stops itself before ssh is cut off.
_LATE_LIMIT = 3300


@dataclass(frozen=True)
class Site:
    """One project's place on a login node, its paths already resolved there."""

    session: SshSession
    mirror: str
    remote_root: str


class SiteTransfer(Protocol):
    """Moves a run's files between the hub and a cluster."""

    @property
    def kind(self) -> Literal["bucket", "rsync"]:
        """How the project reaches the cluster."""
        ...

    async def send(self, site: Site, job_id: str, spec: JobCreate) -> str | None:
        """Put what the run needs on the cluster, its mirror already made.

        Returns the commit of what was sent, None where `spec.git_sha` names it.
        """
        ...

    async def collect(
        self, site: Site, job_id: str, workdir: str, *, late: bool = False
    ) -> DeliveryAnswer:
        """Bring the run's results back, once.

        Answers where they stand, or what was fetched and is still to be applied.
        A `late` call is one no run is waiting on, so it may take longer.
        """
        ...


class BucketTransfer:
    """The cluster reads from and publishes to the bucket itself."""

    kind: Literal["bucket"] = "bucket"

    async def send(self, site: Site, job_id: str, spec: JobCreate) -> None:
        """Send nothing: the wrapper materialises the project on the cluster."""

    async def collect(
        self,
        site: Site,
        job_id: str,
        workdir: str,  # noqa: ARG002 matches SiteTransfer
        *,
        late: bool = False,
    ) -> DeliveryState:
        """Report where the run's proposal stands, delivering it once.

        The state is `delivered` with `delivered.json` and `none` with neither that
        nor a `proposal.sh`. Otherwise the script runs, and the state is `pending`
        when it did not deliver.
        """
        rctl = str(control.control_dir(site.mirror, job_id))
        script = shlex.quote(f"{rctl}/{control.PROPOSAL_SCRIPT}")
        delivered = shlex.quote(f"{rctl}/{control.DELIVERED_FILE}")
        state = await site.session.run(
            f"if [ -e {delivered} ]; then echo delivered; "
            f"elif [ -e {script} ]; then echo run; else echo none; fi",
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT,
        )
        answer = state.stdout.strip()
        if answer in ("none", "delivered"):
            return answer
        limit = f" {_LATE_LIMIT}" if late else ""
        await site.session.run(
            f"bash {script}{limit}", check=False, timeout=_DELIVER_TIMEOUT
        )
        landed = await site.session.run(
            f"[ -e {delivered} ]", check=False, timeout=DEFAULT_RUN_TIMEOUT
        )
        return "delivered" if landed.exit_status == 0 else "pending"
