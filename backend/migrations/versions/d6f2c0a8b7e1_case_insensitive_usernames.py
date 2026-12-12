"""Prevent ambiguous usernames and support case-insensitive login."""

from alembic import op


revision = "d6f2c0a8b7e1"
down_revision = "c41a7e2d910b"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "CREATE UNIQUE INDEX user_username_lower_unique "
        "ON users (lower(username))"
    )


def downgrade():
    op.execute("DROP INDEX user_username_lower_unique")
