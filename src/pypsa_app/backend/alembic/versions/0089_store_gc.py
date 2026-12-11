"""store gc

Revision ID: 0089
Revises: 0088
Create Date: 2026-12-09 12:02:07.780168

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0089"
down_revision: str | Sequence[str] | None = "0088"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "store_gc_candidates",
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column(
            "first_unreachable_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("digest"),
    )
    op.create_table(
        "store_gc_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("last_pass_at", sa.TIMESTAMP(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "store_pending_uploads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "digest", "run_id", name="uq_store_pending_uploads_digest_run"
        ),
    )
    with op.batch_alter_table("store_pending_uploads", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_store_pending_uploads_digest"), ["digest"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_store_pending_uploads_run_id"), ["run_id"], unique=False
        )

    with op.batch_alter_table("runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("log_hash", sa.String(length=64), nullable=True))

    with op.batch_alter_table("store_pointers", schema=None) as batch_op:
        batch_op.add_column(sa.Column("last_used_at", sa.TIMESTAMP(), nullable=True))

    with op.batch_alter_table("store_snapshots", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("pinned", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("store_snapshots", schema=None) as batch_op:
        batch_op.drop_column("pinned")

    with op.batch_alter_table("store_pointers", schema=None) as batch_op:
        batch_op.drop_column("last_used_at")

    with op.batch_alter_table("runs", schema=None) as batch_op:
        batch_op.drop_column("log_hash")

    with op.batch_alter_table("store_pending_uploads", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_store_pending_uploads_run_id"))
        batch_op.drop_index(batch_op.f("ix_store_pending_uploads_digest"))

    op.drop_table("store_pending_uploads")
    op.drop_table("store_gc_state")
    op.drop_table("store_gc_candidates")
