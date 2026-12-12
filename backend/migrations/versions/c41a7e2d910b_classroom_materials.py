"""Class-scoped teaching materials, read receipts and independent practice copies."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "c41a7e2d910b"
down_revision = "b67bd8e7e9bc"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "materials",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("class_id", sa.String(36), sa.ForeignKey("classes.id"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("template_json", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("pinned", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('tip','note','code')", name="material_kind"),
        sa.CheckConstraint("revision >= 1", name="material_revision"),
    )
    op.create_index("ix_materials_class_id", "materials", ["class_id"])
    op.create_index("material_class_feed", "materials", ["class_id", "pinned", "updated_at"])
    op.create_table(
        "material_reads",
        sa.Column("material_id", sa.String(36), sa.ForeignKey("materials.id"), primary_key=True),
        sa.Column("student_id", sa.String(36), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision >= 1", name="material_read_revision"),
    )
    op.create_table(
        "material_practices",
        sa.Column("material_id", sa.String(36), sa.ForeignKey("materials.id"), primary_key=True),
        sa.Column("student_id", sa.String(36), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id"), nullable=False),
    )


def downgrade():
    op.drop_table("material_practices")
    op.drop_table("material_reads")
    op.drop_index("material_class_feed", "materials")
    op.drop_index("ix_materials_class_id", "materials")
    op.drop_table("materials")
