"""add pending signups

Revision ID: 0087
Revises: 0086
Create Date: 2026-12-08 17:30:36.054794

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0087"
down_revision: str | Sequence[str] | None = "0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _refuse_case_only_duplicate_emails() -> None:
    """Stop before `uq_users_email_lower` if users differ only by email case.

    Earlier builds stored emails case-sensitively. Which account owns a shared
    mailbox is an operator's call, so the upgrade names the rows and stops.
    """
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT username, email FROM users WHERE lower(email) IN ("
                "SELECT lower(email) FROM users WHERE email IS NOT NULL "
                "GROUP BY lower(email) HAVING count(*) > 1) "
                "ORDER BY lower(email), email"
            )
        )
        .all()
    )
    if rows:
        listed = ", ".join(f"{username} <{email}>" for username, email in rows)
        msg = (
            f"Users whose emails differ only by case: {listed}. Emails are now "
            "matched case-insensitively. Change or remove the duplicates by "
            "hand, then restart to finish the upgrade."
        )
        raise RuntimeError(msg)


def upgrade() -> None:
    """Upgrade schema."""
    _refuse_case_only_duplicate_emails()
    op.create_table(
        "pending_signups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.Column("expires_at", sa.TIMESTAMP(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
        sa.UniqueConstraint("token_hash"),
    )
    with op.batch_alter_table("pending_signups", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_pending_signups_expires_at"), ["expires_at"], unique=False
        )
    op.create_index(
        "uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_users_email_lower", table_name="users")
    with op.batch_alter_table("pending_signups", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_pending_signups_expires_at"))

    op.drop_table("pending_signups")
