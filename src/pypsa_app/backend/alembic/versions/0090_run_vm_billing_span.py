"""run vm billing span

Revision ID: 0090
Revises: 0089
Create Date: 2026-12-07 17:52:43.850783

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0090"
down_revision: str | Sequence[str] | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("vm_cpus", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("launched_at", sa.TIMESTAMP(), nullable=True))
        batch_op.add_column(sa.Column("stopped_at", sa.TIMESTAMP(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("runs", schema=None) as batch_op:
        batch_op.drop_column("stopped_at")
        batch_op.drop_column("launched_at")
        batch_op.drop_column("vm_cpus")
