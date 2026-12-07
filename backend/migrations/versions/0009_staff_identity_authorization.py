"""Add external staff identities, application grants/scopes and review audit."""

from alembic import op
import sqlalchemy as sa


revision = "0009_staff_authz"
down_revision = "0008_jurisdiction_mapping"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "staff_principals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identity_issuer", sa.String(255), nullable=False),
        sa.Column("identity_subject", sa.String(255), nullable=False),
        sa.Column("directory_subject", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "role IN ('officer', 'department_administrator', 'independent_reviewer', 'senior_authority', 'system_administrator', 'policy_administrator')",
            name="ck_staff_principal_role",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_issuer", "identity_subject", name="uq_staff_identity"),
        sa.UniqueConstraint("directory_subject", name="uq_staff_directory_subject"),
    )
    op.create_index("ix_staff_principals_active_role", "staff_principals", ["active", "role"])

    op.create_table(
        "staff_capability_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("staff_principal_id", sa.Uuid(), nullable=False),
        sa.Column("capability", sa.String(100), nullable=False),
        sa.Column("granted_by_subject", sa.String(255), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_by_subject", sa.String(255), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.ForeignKeyConstraint(["staff_principal_id"], ["staff_principals.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_staff_active_capability", "staff_capability_grants", ["staff_principal_id", "capability"], unique=True, postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_index("ix_staff_capability_active", "staff_capability_grants", ["staff_principal_id", "revoked_at"])

    op.create_table(
        "staff_resource_scopes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("staff_principal_id", sa.Uuid(), nullable=False),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("jurisdiction_id", sa.String(100), nullable=False),
        sa.Column("ward_id", sa.String(100), nullable=True),
        sa.Column("department_id", sa.String(100), nullable=True),
        sa.CheckConstraint(
            "(scope_type = 'jurisdiction' AND jurisdiction_id IS NOT NULL AND ward_id IS NULL AND department_id IS NULL) OR "
            "(scope_type = 'ward' AND jurisdiction_id IS NOT NULL AND ward_id IS NOT NULL AND department_id IS NULL) OR "
            "(scope_type = 'department' AND jurisdiction_id IS NOT NULL AND ward_id IS NULL AND department_id IS NOT NULL)",
            name="ck_staff_resource_scope_shape",
        ),
        sa.ForeignKeyConstraint(["staff_principal_id"], ["staff_principals.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("staff_principal_id", "scope_type", "jurisdiction_id", "ward_id", "department_id", name="uq_staff_resource_scope"),
    )
    op.create_index("ix_staff_scope_jurisdiction", "staff_resource_scopes", ["jurisdiction_id", "ward_id", "department_id"])

    op.create_table(
        "staff_authorization_audit",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(255), nullable=False),
        sa.Column("target_staff_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["target_staff_id"], ["staff_principals.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_staff_auth_audit_target_time", "staff_authorization_audit", ["target_staff_id", "occurred_at"])

    op.create_table(
        "complaint_staff_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("complaint_id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=True),
        sa.Column("routing_proposal_id", sa.Uuid(), nullable=True),
        sa.Column("issue_id", sa.String(80), nullable=True),
        sa.Column("review_type", sa.String(20), nullable=False),
        sa.Column("decision", sa.String(40), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("reviewer_subject", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("review_type IN ('analysis', 'routing')", name="ck_complaint_staff_review_type"),
        sa.ForeignKeyConstraint(["analysis_id"], ["complaint_analysis.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["complaint_id"], ["complaints.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["routing_proposal_id"], ["routing_proposals.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_staff_review_complaint_type_time", "complaint_staff_reviews", ["complaint_id", "review_type", "created_at"])
    op.create_index("ix_staff_review_proposal_issue", "complaint_staff_reviews", ["routing_proposal_id", "issue_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_staff_review_proposal_issue", table_name="complaint_staff_reviews")
    op.drop_index("ix_staff_review_complaint_type_time", table_name="complaint_staff_reviews")
    op.drop_table("complaint_staff_reviews")
    op.drop_index("ix_staff_auth_audit_target_time", table_name="staff_authorization_audit")
    op.drop_table("staff_authorization_audit")
    op.drop_index("ix_staff_scope_jurisdiction", table_name="staff_resource_scopes")
    op.drop_table("staff_resource_scopes")
    op.drop_index("ix_staff_capability_active", table_name="staff_capability_grants")
    op.drop_index("uq_staff_active_capability", table_name="staff_capability_grants")
    op.drop_table("staff_capability_grants")
    op.drop_index("ix_staff_principals_active_role", table_name="staff_principals")
    op.drop_table("staff_principals")
