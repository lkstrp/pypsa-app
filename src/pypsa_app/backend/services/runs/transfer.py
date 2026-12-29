"""Which `SiteTransfer` moves this hub's files to a cluster."""

from __future__ import annotations

from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.runs.delivery import commit_folder, mirror_name_of
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import local_store
from runner import BucketTransfer, RsyncTransfer, SiteTransfer

__all__ = ["site_transfer"]


def _choose() -> SiteTransfer:
    if settings.store_bucket_enabled:
        return BucketTransfer()
    return RsyncTransfer(
        tier=local_store().root,
        name_of=mirror_name_of,
        commit=commit_folder,
    )


_transfer: Holder[SiteTransfer] = Holder(_choose)


def site_transfer() -> SiteTransfer:
    """Return the process's transfer, chosen on first use."""
    return _transfer.current()
