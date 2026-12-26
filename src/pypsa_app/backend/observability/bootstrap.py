"""Process setup: logging and error tracking, once per process."""

from typing import TYPE_CHECKING

from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.observability.tracking import init_error_tracking
from pypsa_app.backend.settings import current
from recordstats import (
    set_cache_capacity,
    set_record_link_roots,
    set_record_pin_dir,
)

if TYPE_CHECKING:
    from pypsa_app.backend.settings import Settings


def bootstrap(settings: "Settings") -> None:
    """Set up logging, Sentry and how this process opens records.

    Idempotent, so any process (API, worker, CLI, flow subprocess) can call it.
    """
    configure_logging(settings.resolved_log_format)
    init_error_tracking(settings)
    set_cache_capacity(settings.networks.record_cache_size)
    # An edit installs a new model, so every open asks the installed one.
    # A snapshot restore links a record's files into the content store.
    set_record_link_roots(lambda: current().store_path)
    set_record_pin_dir(lambda: current().record_pins_path)
