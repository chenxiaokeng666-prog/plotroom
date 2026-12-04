"""A worker may hold several lanes at once.

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("uq_lanes_live_worker", table_name="lanes")


def downgrade() -> None:
    op.create_index(
        "uq_lanes_live_worker",
        "lanes",
        ["worker"],
        unique=True,
        sqlite_where=sa.text("state != 'archived'"),
    )
