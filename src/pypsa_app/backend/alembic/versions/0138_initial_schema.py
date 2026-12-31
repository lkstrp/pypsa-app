"""initial schema

Revision ID: 0138
Revises:
Create Date: 2026-12-31 03:01:06.110588

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0138"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "agent_catalogue_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("bootstrap_refusal_message", sa.Text(), nullable=True),
        sa.Column("bootstrap_refusal_checked_at", sa.TIMESTAMP(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "agent_models",
        sa.Column("id", sa.String(length=512), nullable=False),
        sa.Column("probe_status", sa.String(length=16), nullable=True),
        sa.Column("probe_message", sa.Text(), nullable=True),
        sa.Column("probe_checked_at", sa.TIMESTAMP(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "compute_backends",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("restricted", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "emails",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "template",
            sa.Enum(
                "verification",
                "signup_attempt",
                "new_user_pending",
                "account_approved",
                name="emailtemplate",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.Column("recipient", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("failed_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "instances",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("started_at", sa.TIMESTAMP(), nullable=False),
        sa.Column("heartbeat_at", sa.TIMESTAMP(), nullable=False),
        sa.Column("hostname", sa.String(length=255), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("kinds", sa.String(length=64), server_default=",", nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("ref_id", sa.Uuid(), nullable=False),
        sa.Column("group_key", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("claimed_by", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.TIMESTAMP(), nullable=True),
        sa.Column("run_after", sa.TIMESTAMP(), nullable=True),
        sa.Column(
            "cancel_requested", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("cancel_reason", sa.String(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("done_at", sa.TIMESTAMP(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.create_index(
            "ix_jobs_claim", ["kind", "done_at", "lease_until"], unique=False
        )
        batch_op.create_index(
            "uq_jobs_group_held",
            ["group_key"],
            unique=True,
            sqlite_where=sa.text("claimed_by IS NOT NULL AND done_at IS NULL"),
            postgresql_where=sa.text("claimed_by IS NOT NULL AND done_at IS NULL"),
        )
        batch_op.create_index(
            "uq_jobs_ref_open",
            ["kind", "ref_id"],
            unique=True,
            sqlite_where=sa.text("done_at IS NULL"),
            postgresql_where=sa.text("done_at IS NULL"),
        )

    op.create_table(
        "pending_signups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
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

    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("forked_from_id", sa.Uuid(), nullable=True),
        sa.Column("path", sa.Text(), nullable=True),
        sa.Column("folder_identity", sa.String(length=64), nullable=True),
        sa.Column("workflow_url", sa.Text(), nullable=True),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("workflow_ref", sa.Text(), nullable=True),
        sa.Column("workflow_error", sa.Text(), nullable=True),
        sa.Column("workflow_sha", sa.String(length=40), nullable=True),
        sa.Column("template_id", sa.Uuid(), nullable=True),
        sa.Column(
            "source_state",
            sa.Enum(
                "unfilled", "filled", name="sourcestate", native_enum=False, length=32
            ),
            nullable=True,
        ),
        sa.Column("snapshot_version", sa.Integer(), nullable=True),
        sa.Column("committed_at", sa.TIMESTAMP(), nullable=True),
        sa.Column(
            "instance_visible", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "name_is_default", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["forked_from_id"], ["projects.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["workflow_templates.id"],
            name="fk_projects_template_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("path"),
    )
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_projects_forked_from_id"), ["forked_from_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_projects_instance_visible"),
            ["instance_visible"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_projects_template_id"), ["template_id"], unique=False
        )

    op.create_table(
        "runtime_settings",
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.String(length=128), nullable=True),
        sa.PrimaryKeyConstraint("key"),
    )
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
        "store_names",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "tier",
            sa.Enum("public", name="storetier", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tier", "name", name="uq_store_names_tier_name"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("avatar_url", sa.String(length=512), nullable=True),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.Column("last_login", sa.TIMESTAMP(), nullable=True),
        sa.Column(
            "role",
            sa.Enum("admin", "member", name="userrole", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "active",
                "disabled",
                name="userstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_users_email"), ["email"], unique=True)
        batch_op.create_index(batch_op.f("ix_users_role"), ["role"], unique=False)
        batch_op.create_index(batch_op.f("ix_users_status"), ["status"], unique=False)

    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("parent_session_id", sa.Uuid(), nullable=True),
        sa.Column("parent_message_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "title_source",
            sa.Enum(
                "derived",
                "generated",
                "user",
                name="titlesource",
                native_enum=False,
                length=32,
            ),
            server_default="derived",
            nullable=False,
        ),
        sa.Column("title_set_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("model_overrides", sa.JSON(), nullable=False),
        sa.Column("graph_state", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["parent_message_id"],
            ["agent_messages.id"],
            name="fk_agent_sessions_parent_message_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
        sa.ForeignKeyConstraint(
            ["parent_session_id"], ["agent_sessions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("agent_sessions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_agent_sessions_parent_session_id"),
            ["parent_session_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_agent_sessions_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_agent_sessions_user_id"), ["user_id"], unique=False
        )

    op.create_table(
        "backend_allowlist",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("backend_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["backend_id"], ["compute_backends.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "backend_id"),
    )
    op.create_table(
        "federated_identities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("issuer", sa.String(length=512), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.Column("last_login", sa.TIMESTAMP(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "issuer", "subject", name="uq_federated_identity_issuer_subject"
        ),
    )
    with op.batch_alter_table("federated_identities", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_federated_identities_user_id"), ["user_id"], unique=False
        )

    op.create_table(
        "ledger",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column(
            "kind",
            sa.Enum(
                "usage",
                "grant",
                "topup",
                "signup",
                "purchase",
                name="ledgerkind",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "meter",
            sa.Enum(
                "llm", "compute", "exec", name="meter", native_enum=False, length=32
            ),
            nullable=True,
        ),
        sa.Column("resource", sa.String(length=255), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("quantity", sa.Numeric(precision=24, scale=6), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=24, scale=9), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=True),
        sa.Column("source_id", sa.String(length=255), nullable=True),
        sa.Column("source_part", sa.String(length=255), nullable=True),
        sa.Column("watermark", sa.Numeric(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("ledger", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_ledger_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_ledger_user_id"), ["user_id"], unique=False
        )
        batch_op.create_index(
            "uq_ledger_source_watermark",
            ["source_kind", "source_id", "source_part", "watermark"],
            unique=True,
            sqlite_where=sa.text("watermark IS NOT NULL"),
            postgresql_where=sa.text("watermark IS NOT NULL"),
        )

    op.create_table(
        "network_source_verdicts",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("mtime_ns", sa.BigInteger(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "failed",
                "not_network",
                name="verdictkind",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "origin",
            sa.Enum(
                "converted", "upload", name="sourceorigin", native_enum=False, length=32
            ),
            nullable=False,
        ),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("transient", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("retry_at", sa.TIMESTAMP(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "path"),
    )
    op.create_table(
        "project_members",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "role",
            sa.Enum(
                "owner",
                "editor",
                "viewer",
                name="projectrole",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "user_id"),
    )
    op.create_table(
        "wallets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "holder_kind",
            sa.Enum("user", name="holderkind", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("monthly_credit", sa.BigInteger(), nullable=True),
        sa.Column("hard_limit", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("topup_month", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_table(
        "workdir_writes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column(
            "cause",
            sa.Enum(
                "run",
                "turn",
                "upload",
                "write",
                "backfill",
                "template",
                name="snapshotcause",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("workdir_writes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_workdir_writes_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "workflow_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.String(length=255), nullable=False),
        sa.Column("commit", sa.String(length=40), nullable=False),
        sa.Column("pinned_ref", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "model_id", "commit", name="uq_workflow_templates_model_commit"
        ),
        sa.UniqueConstraint("project_id"),
    )
    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("step_id", sa.String(length=16), nullable=False),
        sa.Column("prompt_id", sa.Uuid(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.Column("context", sa.JSON(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "complete",
                "queued",
                "streaming",
                "error",
                "cancelled",
                "interrupted",
                name="messagestatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("model_messages", sa.JSON(), nullable=True),
        sa.Column("compact_summary", sa.Text(), nullable=True),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.TIMESTAMP(), nullable=True),
        sa.Column(
            "parts_seq", sa.String(length=32), server_default="0-0", nullable=False
        ),
        sa.Column("failure", sa.JSON(), nullable=True),
        sa.Column("turn_changes", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["prompt_id"], ["agent_messages.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("agent_messages", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_agent_messages_prompt_id"), ["prompt_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_agent_messages_session_id"), ["session_id"], unique=False
        )
        batch_op.create_index(
            "ix_agent_messages_session_step", ["session_id", "step_id"], unique=False
        )
        batch_op.create_index(
            "uq_agent_messages_active_reply",
            ["prompt_id"],
            unique=True,
            sqlite_where=sa.text("active = 1 AND prompt_id IS NOT NULL"),
            postgresql_where=sa.text("active AND prompt_id IS NOT NULL"),
        )
        batch_op.create_index(
            "uq_agent_messages_streaming",
            ["session_id"],
            unique=True,
            sqlite_where=sa.text("status IN ('queued', 'streaming')"),
            postgresql_where=sa.text("status IN ('queued', 'streaming')"),
        )

    op.create_table(
        "agent_monitors",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("deadline", sa.TIMESTAMP(), nullable=True),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("outcome", sa.JSON(), nullable=True),
        sa.Column("branch_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("settled_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("early_fired_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("delivered_message_id", sa.Uuid(), nullable=True),
        sa.Column("early_delivered_message_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("agent_monitors", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_agent_monitors_delivered_message_id"),
            ["delivered_message_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_agent_monitors_early_delivered_message_id"),
            ["early_delivered_message_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_agent_monitors_session_id"), ["session_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_agent_monitors_state"), ["state"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_agent_monitors_subject_id"), ["subject_id"], unique=False
        )

    op.create_table(
        "studies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("specs", sa.JSON(), nullable=False),
        sa.Column("bundle", sa.JSON(), nullable=True),
        sa.Column("review", sa.JSON(), nullable=True),
        sa.Column("review_bundle_hash", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(), nullable=False),
        sa.Column("closed_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("workflow_base", sa.String(length=64), nullable=True),
        sa.Column("leftovers_checked", sa.Boolean(), nullable=False),
        sa.Column("leftover_edits", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("result_run_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("studies", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_studies_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_studies_session_id"), ["session_id"], unique=False
        )

    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("agent", sa.String(length=255), nullable=False),
        sa.Column("parent_call_id", sa.String(length=255), nullable=True),
        sa.Column("call_id", sa.String(length=255), nullable=True),
        sa.Column("input", sa.JSON(), nullable=False),
        sa.Column("output", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=9), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.TIMESTAMP(), nullable=False),
        sa.Column("finished_at", sa.TIMESTAMP(), nullable=True),
        sa.ForeignKeyConstraint(
            ["message_id"], ["agent_messages.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_agent_runs_message_id"), ["message_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_agent_runs_session_id"), ["session_id"], unique=False
        )

    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=True),
        sa.Column("listed", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("listed_by_message_id", sa.Uuid(), nullable=True),
        sa.Column("kept", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("renamed_at", sa.TIMESTAMP(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["listed_by_message_id"], ["agent_messages.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_documents_listed_by_message_id"),
            ["listed_by_message_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_documents_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            "uq_documents_project_kind_slug",
            ["project_id", "kind", "slug"],
            unique=True,
        )

    op.create_table(
        "runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("backend_id", sa.Uuid(), nullable=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("agent_session_id", sa.Uuid(), nullable=True),
        sa.Column("study_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.Column("workflow", sa.Text(), nullable=False),
        sa.Column("configfile", sa.String(length=512), nullable=True),
        sa.Column("snakemake_args", sa.JSON(), nullable=True),
        sa.Column("keep", sa.JSON(), nullable=True),
        sa.Column("config_snapshot", sa.Text(), nullable=True),
        sa.Column("record_snapshot", sa.Text(), nullable=True),
        sa.Column("store_token_hash", sa.String(length=64), nullable=True),
        sa.Column("log_hash", sa.String(length=64), nullable=True),
        sa.Column("git_sha", sa.String(length=64), nullable=True),
        sa.Column("user_head_sha", sa.String(length=64), nullable=True),
        sa.Column(
            "delivery",
            sa.Enum(
                "none",
                "pending",
                "done",
                name="rundelivery",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("publish_conflicts", sa.JSON(), nullable=True),
        sa.Column(
            "transfer",
            sa.Enum(
                "in_place",
                "bucket",
                "rsync",
                name="runtransfer",
                native_enum=False,
                length=32,
            ),
            nullable=True,
        ),
        sa.Column("files_not_applied", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("delivery_note", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "QUEUED",
                "RUNNING",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                "CRASHED",
                name="runstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column(
            "log_state",
            sa.Enum(
                "none",
                "live",
                "archiving",
                "archived",
                "local",
                "partial",
                "lost",
                name="runlogstate",
                native_enum=False,
                length=32,
            ),
            nullable=True,
        ),
        sa.Column("status_reason", sa.Text(), nullable=True),
        sa.Column("started_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("completed_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("vm_cpus", sa.Integer(), nullable=True),
        sa.Column("launched_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("stopped_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("total_job_count", sa.Integer(), nullable=True),
        sa.Column("jobs_finished", sa.Integer(), nullable=True),
        sa.Column("rulegraph", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("telemetry_missing", sa.Boolean(), nullable=True),
        sa.Column("telemetry_dropped", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_session_id"], ["agent_sessions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["backend_id"], ["compute_backends.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["study_id"], ["studies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("store_token_hash"),
    )
    with op.batch_alter_table("runs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_runs_agent_session_id"), ["agent_session_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_runs_backend_id"), ["backend_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_runs_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_runs_study_id"), ["study_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_runs_user_id"), ["user_id"], unique=False)

    op.create_table(
        "board_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column(
            "scope_kind",
            sa.Enum(
                "results",
                "inputs",
                "compare",
                "figure",
                name="boardkindname",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("scope_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("flipped", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "origin",
            sa.Enum(
                "asked",
                "adjusted",
                "added",
                name="entryorigin",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("board_entries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_board_entries_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_board_entries_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            "ix_board_entries_scope",
            ["project_id", "scope_kind", "scope_id"],
            unique=False,
        )
        batch_op.create_index(
            "uq_board_entries_document",
            ["project_id", "scope_kind", "scope_id", "document_id"],
            unique=True,
            sqlite_where=sa.text("document_id IS NOT NULL"),
            postgresql_where=sa.text("document_id IS NOT NULL"),
        )
        batch_op.create_index(
            "uq_board_entries_slug",
            ["project_id", "scope_kind", "scope_id", "slug"],
            unique=True,
            sqlite_where=sa.text("slug IS NOT NULL"),
            postgresql_where=sa.text("slug IS NOT NULL"),
        )

    op.create_table(
        "document_versions",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column(
            "by_assistant", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("autosave", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["message_id"], ["agent_messages.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("document_id", "number"),
    )
    with op.batch_alter_table("document_versions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_document_versions_message_id"), ["message_id"], unique=False
        )

    op.create_table(
        "run_inputs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=True),
        sa.Column("hash", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=16), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "path", name="uq_run_inputs_run_path"),
    )
    with op.batch_alter_table("run_inputs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_run_inputs_hash"), ["hash"], unique=False)

    op.create_table(
        "run_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("snakemake_job_id", sa.Integer(), nullable=False),
        sa.Column("rule", sa.String(length=255), nullable=False),
        sa.Column("wildcards", sa.JSON(), nullable=True),
        sa.Column("resources", sa.JSON(), nullable=True),
        sa.Column("threads", sa.Integer(), nullable=True),
        sa.Column("inputs", sa.JSON(), nullable=True),
        sa.Column("outputs", sa.JSON(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "QUEUED",
                "RUNNING",
                "COMPLETED",
                "FAILED",
                name="runjobstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("started_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("finished_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("shellcmd", sa.Text(), nullable=True),
        sa.Column("log_path", sa.Text(), nullable=True),
        sa.Column("benchmark_path", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("traceback", sa.Text(), nullable=True),
        sa.Column("wall_seconds", sa.Float(), nullable=True),
        sa.Column("max_rss_mb", sa.Float(), nullable=True),
        sa.Column("cpu_seconds", sa.Float(), nullable=True),
        sa.Column("io_in_mb", sa.Float(), nullable=True),
        sa.Column("io_out_mb", sa.Float(), nullable=True),
        sa.Column(
            "cache",
            sa.Enum("HIT", "STORED", name="runjobcache", native_enum=False, length=32),
            nullable=True,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("scheduler_job_id", sa.String(length=64), nullable=True),
        sa.Column(
            "cause_class",
            sa.Enum(
                "config",
                "input-data",
                "solver",
                "resource-kill",
                "external-transient",
                "scheduler-infra",
                "unknown",
                name="runjobcauseclass",
                native_enum=False,
                length=32,
            ),
            nullable=True,
        ),
        sa.Column("cause", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id", "snakemake_job_id", name="uq_run_jobs_run_snakemake_job"
        ),
    )
    with op.batch_alter_table("run_jobs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_run_jobs_rule"), ["rule"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_run_jobs_run_id"), ["run_id"], unique=False
        )

    op.create_table(
        "run_log_segments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("offset", sa.BigInteger(), nullable=False),
        sa.Column("length", sa.BigInteger(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("cursor", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "seq", name="uq_run_log_segments_run_seq"),
    )
    with op.batch_alter_table("run_log_segments", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_run_log_segments_digest"), ["digest"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_run_log_segments_run_id"), ["run_id"], unique=False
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

    op.create_table(
        "store_publish_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column(
            "cause",
            sa.Enum(
                "run",
                "turn",
                "upload",
                "write",
                "backfill",
                "template",
                name="snapshotcause",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("store_publish_requests", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_store_publish_requests_project_id"),
            ["project_id"],
            unique=False,
        )

    op.create_table(
        "store_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("bundle_hash", sa.String(length=64), nullable=True),
        sa.Column("refs_digest", sa.String(length=64), nullable=True),
        sa.Column("origin_url", sa.Text(), nullable=True),
        sa.Column("pinned_ref", sa.Text(), nullable=True),
        sa.Column("git_sha", sa.String(length=64), nullable=True),
        sa.Column("tracked_links", sa.JSON(), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column(
            "cause",
            sa.Enum(
                "run",
                "turn",
                "upload",
                "write",
                "backfill",
                "template",
                name="snapshotcause",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("pinned", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("conflicts", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id", "version", name="uq_store_snapshots_project_version"
        ),
    )
    op.create_table(
        "study_runs",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("bundle", sa.JSON(), nullable=False),
        sa.Column("verify", sa.JSON(), nullable=False),
        sa.Column("verify_evidence", sa.JSON(), nullable=True),
        sa.Column("verify_evidence_version", sa.Integer(), nullable=True),
        sa.Column("trigger", sa.String(length=16), nullable=True),
        sa.Column("review", sa.JSON(), nullable=True),
        sa.Column("submitted_at", sa.TIMESTAMP(), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=True),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column(
            "cause",
            sa.Enum(
                "config",
                "input-data",
                "solver",
                "resource-kill",
                "external-transient",
                "scheduler-infra",
                "unknown",
                name="runjobcauseclass",
                native_enum=False,
                length=32,
            ),
            nullable=True,
        ),
        sa.Column("settled_at", sa.TIMESTAMP(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["study_id"], ["studies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id"),
    )
    with op.batch_alter_table("study_runs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_study_runs_study_id"), ["study_id"], unique=False
        )

    op.create_table(
        "store_pointers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "tier",
            sa.Enum("public", name="storetier", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column(
            "namespace",
            sa.Enum(
                "cache", "snapshot", name="storenamespace", native_enum=False, length=32
            ),
            server_default="cache",
            nullable=False,
        ),
        sa.Column("snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("key", sa.String(length=512), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("mtime_ns", sa.BigInteger(), nullable=True),
        sa.Column("mode", sa.Integer(), nullable=True),
        sa.Column("tracked", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("producer_run_id", sa.Uuid(), nullable=True),
        sa.Column("last_used_at", sa.TIMESTAMP(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["producer_run_id"], ["runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["snapshot_id"], ["store_snapshots.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("store_pointers", schema=None) as batch_op:
        batch_op.create_index("ix_store_pointers_hash", ["hash"], unique=False)
        batch_op.create_index(
            "uq_store_pointers_cache_key",
            ["tier", "key"],
            unique=True,
            sqlite_where=sa.text("namespace = 'cache'"),
            postgresql_where=sa.text("namespace = 'cache'"),
        )
        batch_op.create_index(
            "uq_store_pointers_snapshot_path",
            ["snapshot_id", "key"],
            unique=True,
            sqlite_where=sa.text("namespace = 'snapshot'"),
            postgresql_where=sa.text("namespace = 'snapshot'"),
        )

    op.create_table(
        "store_snapshot_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.String(length=512), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "dir", "link", name="snapshotentrykind", native_enum=False, length=32
            ),
            nullable=False,
        ),
        sa.Column("target", sa.Text(), nullable=True),
        sa.Column("mtime_ns", sa.BigInteger(), nullable=True),
        sa.Column("mode", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["snapshot_id"], ["store_snapshots.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "snapshot_id", "path", name="uq_store_snapshot_entries_path"
        ),
    )

    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key(
            "fk_projects_template_id",
            "projects",
            "workflow_templates",
            ["template_id"],
            ["id"],
            ondelete="SET NULL",
        )

    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key(
            "fk_agent_sessions_parent_message_id",
            "agent_sessions",
            "agent_messages",
            ["parent_message_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_index(
        "uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True
    )

    op.create_index(
        "uq_users_username_lower", "users", [sa.text("lower(username)")], unique=True
    )


def downgrade() -> None:
    """Greenfield policy: wipe and recreate, never downgrade."""
    raise NotImplementedError
