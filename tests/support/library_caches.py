"""Drop what third-party process-wide caches keep of a finished test."""

import anyio.lowlevel


def drop_compiled_statements() -> None:
    """Empty the mappers' statement caches, whose keys hold each test's own dialect."""
    from pypsa_app.backend.models.base import Base

    for mapper in Base.registry.mappers:
        mapper._compiled_cache.clear()


def drop_closed_loops() -> None:
    """Forget closed loops, whose weak-keyed entries hold a task that holds the loop."""
    run_vars = anyio.lowlevel._run_vars
    for loop in list(run_vars):
        # Keys are backend-specific, not all have `is_closed`.
        if getattr(loop, "is_closed", lambda: False)():
            run_vars.pop(loop, None)
