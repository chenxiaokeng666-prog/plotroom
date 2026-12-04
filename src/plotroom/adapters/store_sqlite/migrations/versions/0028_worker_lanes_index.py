"""Keep a worker's open lanes indexed now that it may hold several.

0027 dropped the unique index, which was also the only one a worker's lanes were found by.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_lanes_live_worker",
        "lanes",
        ["worker", "id"],
        sqlite_where=sa.text("state != 'archived'"),
    )


def downgrade() -> None:
    op.drop_index("ix_lanes_live_worker", table_name="lanes")
