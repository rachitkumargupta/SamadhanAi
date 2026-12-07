"""Add explicit jurisdiction, ward, and location alias references.

Revision ID: 0008_jurisdiction_mapping
Revises: 0007_agent3_gemini_verification
"""
from alembic import op
import sqlalchemy as sa


revision = "0008_jurisdiction_mapping"
down_revision = "0007_agent3_gemini_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("routing_department_references", "routing_officer_eligibility", "routing_sla_policies", "monitoring_authorities"):
        op.add_column(table, sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "jurisdiction_references",
        sa.Column("jurisdiction_id", sa.String(100), primary_key=True),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("timezone_name", sa.String(100), nullable=False),
        sa.Column("source_reference", sa.String(500), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "ward_references",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("jurisdiction_id", sa.String(100), nullable=False),
        sa.Column("ward_id", sa.String(100), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("source_reference", sa.String(500), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["jurisdiction_id"], ["jurisdiction_references.jurisdiction_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jurisdiction_id", "ward_id", name="uq_ward_reference_scope"),
    )
    op.create_table(
        "location_jurisdiction_mappings",
        sa.Column("normalized_alias", sa.String(180), primary_key=True),
        sa.Column("display_alias", sa.String(180), nullable=False),
        sa.Column("jurisdiction_id", sa.String(100), nullable=False),
        sa.Column("ward_id", sa.String(100), nullable=False),
        sa.Column("source_reference", sa.String(500), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["jurisdiction_id"], ["jurisdiction_references.jurisdiction_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["jurisdiction_id", "ward_id"],
            ["ward_references.jurisdiction_id", "ward_references.ward_id"],
            ondelete="RESTRICT",
        ),
    )
    op.create_index("ix_location_jurisdiction_active", "location_jurisdiction_mappings", ["active", "jurisdiction_id", "ward_id"])
    op.add_column("complaints", sa.Column("ward_id", sa.String(100), nullable=True))
    op.create_index("ix_complaints_jurisdiction_ward", "complaints", ["jurisdiction_id", "ward_id"])


def downgrade() -> None:
    op.drop_index("ix_complaints_jurisdiction_ward", table_name="complaints")
    op.drop_column("complaints", "ward_id")
    op.drop_index("ix_location_jurisdiction_active", table_name="location_jurisdiction_mappings")
    op.drop_table("location_jurisdiction_mappings")
    op.drop_table("ward_references")
    op.drop_table("jurisdiction_references")
    for table in ("monitoring_authorities", "routing_sla_policies", "routing_officer_eligibility", "routing_department_references"):
        op.drop_column(table, "synthetic")
