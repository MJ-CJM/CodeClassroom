"""Add reversible withdrawal and copy-on-write template history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "e71b49cd2102"
down_revision = "d6f2c0a8b7e1"
branch_labels = depends_on = None


def upgrade():
    for field in ("deleted_at", "updated_at"):
        op.add_column("assignments", sa.Column(field, sa.DateTime(timezone=True)))
    for field in ("revision", "template_version"):
        op.add_column("assignments", sa.Column(field, sa.Integer(), nullable=False, server_default="1"))
    op.add_column("projects", sa.Column("template_version", sa.Integer()))
    op.add_column("projects", sa.Column("is_preview", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "template_corrections",
        sa.Column("assignment_id", sa.String(36), sa.ForeignKey("assignments.id"), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("previous_template", JSONB, nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("template_corrections")
    for field in ("template_version", "is_preview"):
        op.drop_column("projects", field)
    for field in ("deleted_at", "updated_at", "revision", "template_version"):
        op.drop_column("assignments", field)
