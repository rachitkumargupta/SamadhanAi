"""Use approved jurisdiction timezones and persist verification milestones.

Revision ID: 0007_agent3_gemini_verification
Revises: 0006_resolution_routing
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_agent3_gemini_verification"
down_revision = "0006_resolution_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "routing_department_references",
        sa.Column("timezone_name", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "monitoring_cases",
        sa.Column("jurisdiction_timezone", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "monitoring_cases",
        sa.Column("verification_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "monitoring_cases",
        sa.Column("verification_reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_monitoring_cases_verification_reminder",
        "monitoring_cases",
        ["verification_status", "verification_started_at", "verification_reminder_sent_at"],
    )
    # Preserve existing verification windows. UTC is the explicit fallback until
    # approved jurisdiction timezone data is added; old 168-hour deadlines remain
    # equivalent to seven calendar days in UTC.
    op.execute(sa.text(
        "UPDATE monitoring_cases "
        "SET verification_started_at = work_completed_at, "
        "verification_deadline_at = work_completed_at + INTERVAL '168 hours' "
        "WHERE verification_started_at IS NULL "
        "AND work_completed_at IS NOT NULL "
        "AND verification_deadline_at IS NOT NULL"
    ))


def downgrade() -> None:
    op.drop_index("ix_monitoring_cases_verification_reminder", table_name="monitoring_cases")
    op.drop_column("monitoring_cases", "verification_reminder_sent_at")
    op.drop_column("monitoring_cases", "verification_started_at")
    op.drop_column("monitoring_cases", "jurisdiction_timezone")
    op.drop_column("routing_department_references", "timezone_name")
