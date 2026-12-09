"""drop feedback table

Revision ID: 0087
Revises: 0086
Create Date: 2026-12-08 18:56:37.205115

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import sqlite

# revision identifiers, used by Alembic.
revision: str = "0087"
down_revision: str | Sequence[str] | None = "0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("feedback", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_feedback_created_at"))
        batch_op.drop_index(batch_op.f("ix_feedback_message_id"))
        batch_op.drop_index(batch_op.f("ix_feedback_user_id"))

    # Ratings and reports are not exported: feedback now goes to the console.
    op.drop_table("feedback")


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table(
        "feedback",
        sa.Column("id", sa.CHAR(length=32), nullable=False),
        sa.Column("user_id", sa.CHAR(length=32), nullable=False),
        sa.Column("kind", sa.VARCHAR(length=16), nullable=False),
        sa.Column("message_id", sa.CHAR(length=32), nullable=True),
        sa.Column("rating", sa.INTEGER(), nullable=True),
        sa.Column("tags", sqlite.JSON(), nullable=False),
        sa.Column("comment", sa.TEXT(), nullable=True),
        sa.Column("context", sqlite.JSON(), nullable=False),
        sa.Column("snapshot", sqlite.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["message_id"], ["agent_messages.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "message_id", name=op.f("uq_feedback_user_message")
        ),
    )
    with op.batch_alter_table("feedback", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_feedback_user_id"), ["user_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_feedback_message_id"), ["message_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_feedback_created_at"), ["created_at"], unique=False
        )
