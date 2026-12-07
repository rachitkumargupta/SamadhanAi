"""Add anonymous complaint access credentials and persistent rate limits.

Revision ID: 0005_anonymous_complaint_access
Revises: 0004_agent3_monitoring
"""
from alembic import op
import sqlalchemy as sa


revision = "0005_anonymous_complaint_access"
down_revision = "0004_agent3_monitoring"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "anonymous_complaint_credentials",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("token_verifier", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["complaint_id"], ["complaints.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_verifier", name="uq_anonymous_credential_verifier"),
    )
    op.create_index(
        "ix_anonymous_credentials_complaint_created",
        "anonymous_complaint_credentials",
        ["complaint_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "anonymous_access_rate_limits",
        sa.Column("bucket_key", sa.String(length=64), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("bucket_key"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_anonymous_rate_limit_attempt_count"),
    )


def downgrade() -> None:
    op.drop_table("anonymous_access_rate_limits")
    op.drop_index(
        "ix_anonymous_credentials_complaint_created",
        table_name="anonymous_complaint_credentials",
    )
    op.drop_table("anonymous_complaint_credentials")
