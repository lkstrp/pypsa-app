"""Export spans in memory and read them back."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.settings import install_overrides

if TYPE_CHECKING:
    from collections.abc import Iterator

    from opentelemetry.sdk.trace import ReadableSpan


def fresh_telemetry() -> Iterator[None]:
    """Reset instrumentation and the telemetry singleton, both process-global."""
    telemetry.reset()
    install_overrides(infra={"telemetry_salt": "test-salt"})
    yield
    telemetry.reset()


def tracing(level: str = "metadata") -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter, level=level)
    return exporter


def finished(exporter: InMemorySpanExporter) -> list[ReadableSpan]:
    provider = telemetry.configure()
    if provider is not None:
        provider.force_flush()
    return list(exporter.get_finished_spans())
