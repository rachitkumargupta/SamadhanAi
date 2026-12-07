"""Persist Agent 2 proposals, composite children and approved routing references.

Revision ID: 0006_resolution_routing
Revises: 0005_anonymous_complaint_access
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_resolution_routing"
down_revision = "0005_anonymous_complaint_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("complaints", sa.Column("parent_complaint_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("complaints", sa.Column("child_issue_key", sa.String(64), nullable=True))
    op.add_column("complaints", sa.Column("jurisdiction_id", sa.String(100), nullable=True))
    op.create_foreign_key("fk_complaints_parent_complaint", "complaints", "complaints", ["parent_complaint_id"], ["id"], ondelete="RESTRICT")
    op.create_unique_constraint("uq_complaint_child_issue", "complaints", ["parent_complaint_id", "child_issue_key"])
    op.add_column("background_jobs", sa.Column("payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))

    op.create_table(
        "routing_proposals",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("analysis_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["complaint_id"], ["complaints.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["analysis_id"], ["complaint_analysis.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["agent_run_id"], ["agent_runs.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("analysis_id", name="uq_routing_proposal_analysis"),
    )
    op.create_index("ix_routing_proposals_complaint_created", "routing_proposals", ["complaint_id", "created_at"])
    op.create_table(
        "routing_department_references",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("jurisdiction_id", sa.String(100), nullable=False),
        sa.Column("department_id", sa.String(100), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("source_reference", sa.String(500), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jurisdiction_id", "department_id", name="uq_routing_department_scope"),
    )
    op.create_table(
        "routing_officer_eligibility",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("jurisdiction_id", sa.String(100), nullable=False),
        sa.Column("department_id", sa.String(100), nullable=False),
        sa.Column("officer_subject", sa.String(255), nullable=False),
        sa.Column("workload", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("source_reference", sa.String(500), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jurisdiction_id", "department_id", "officer_subject", name="uq_routing_officer_scope"),
        sa.CheckConstraint("workload >= 0 AND capacity > 0", name="ck_routing_officer_workload"),
    )
    op.create_table(
        "routing_sla_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("jurisdiction_id", sa.String(100), nullable=False),
        sa.Column("department_id", sa.String(100), nullable=False),
        sa.Column("policy_id", sa.String(100), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("source_reference", sa.String(500), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jurisdiction_id", "department_id", "policy_id", "version", name="uq_routing_sla_scope_version"),
        sa.CheckConstraint("duration_seconds > 0", name="ck_routing_sla_duration"),
    )


def downgrade() -> None:
    op.drop_table("routing_sla_policies")
    op.drop_table("routing_officer_eligibility")
    op.drop_table("routing_department_references")
    op.drop_index("ix_routing_proposals_complaint_created", table_name="routing_proposals")
    op.drop_table("routing_proposals")
    op.drop_column("background_jobs", "payload")
    op.drop_constraint("uq_complaint_child_issue", "complaints", type_="unique")
    op.drop_constraint("fk_complaints_parent_complaint", "complaints", type_="foreignkey")
    op.drop_column("complaints", "jurisdiction_id")
    op.drop_column("complaints", "child_issue_key")
    op.drop_column("complaints", "parent_complaint_id")
