"""The bundle gate's pure merge.

It merges the cross-field, config-static, citation and reference checks.
"""

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

from pypsa_app.backend.schemas.study import Bundle, Verdict
from pypsa_app.backend.services.study.checks.citations import (
    CardResolver,
    check_citations,
)
from pypsa_app.backend.services.study.checks.config_static import (
    ConsumerIndex,
    EditIndex,
    QuoteIndex,
    check_config_static,
)
from pypsa_app.backend.services.study.checks.cross_field import check_cross_field
from pypsa_app.backend.services.study.checks.reference import (
    Reference,
    check_reference,
)


def check_bundle(  # noqa: PLR0913 - one merge, the arguments are its checks' inputs
    bundle: Bundle,
    *,
    prior_run_ids: Collection[UUID],
    schema: dict[str, Any] | None,
    default_cfg: dict[str, Any] | None,
    consumers: ConsumerIndex | None,
    settled: Mapping[str, Any],
    cards: CardResolver | None,
    workflow_sha: str | None,
    reference: Reference | None = None,
    run_dir: str | None = None,
    newly_read: EditIndex | None = None,
    newly_quoted: QuoteIndex | None = None,
) -> Verdict:
    """Every pure check on a bundle, merged into one verdict. Pure."""
    verdict = check_cross_field(bundle, prior_run_ids=prior_run_ids)
    verdict.merge(
        check_config_static(
            bundle.changes,
            schema=schema,
            default_cfg=default_cfg,
            consumers=consumers,
            newly_read=newly_read,
            newly_quoted=newly_quoted,
        )
    )
    verdict.merge(
        check_citations(
            bundle.changes, settled=settled, cards=cards, workflow_sha=workflow_sha
        )
    )
    verdict.merge(
        check_reference(
            reference,
            name=bundle.reference,
            workflow_sha=workflow_sha,
            run_dir=run_dir,
        )
    )
    return verdict
