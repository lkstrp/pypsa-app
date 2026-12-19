"""Query and build `RunLogSegment` rows, the live console log slices."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import RunLogSegment

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


def segment_rows(db: Session, run_id: uuid.UUID) -> list[RunLogSegment]:
    """Return the run's segment rows in `seq` order, fresh from the database."""
    db.expire_all()
    return list(
        db.scalars(
            select(RunLogSegment)
            .where(RunLogSegment.run_id == run_id)
            .order_by(RunLogSegment.seq)
        )
    )


def add_segment(
    db: Session, run_id: uuid.UUID, digest: str, seq: int = 0
) -> RunLogSegment:
    """Commit a one-byte segment row at offset 0 naming ``digest``."""
    row = RunLogSegment(run_id=run_id, seq=seq, offset=0, length=1, digest=digest)
    db.add(row)
    db.commit()
    return row
