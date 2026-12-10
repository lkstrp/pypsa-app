"""stamp fired run monitors

Revision ID: 0091
Revises: 0090
Create Date: 2026-12-10 16:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0091"
down_revision: str | Sequence[str] | None = "0090"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # A fired run monitor is re-armed once its study run settles after it. Rows
    # fired before that rule may sit behind a verdict they already delivered, so
    # they start out as having seen the current one.
    op.execute(
        """
        UPDATE agent_monitors
        SET settled_at = (
            SELECT study_runs.settled_at FROM study_runs
            WHERE study_runs.run_id = agent_monitors.subject_id
        )
        WHERE kind = 'run'
          AND state = 'fired'
          AND EXISTS (
            SELECT 1 FROM study_runs
            WHERE study_runs.run_id = agent_monitors.subject_id
              AND study_runs.settled_at > agent_monitors.settled_at
          )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    # The stamps it overwrote are not kept, and the older ones only re-wake.
