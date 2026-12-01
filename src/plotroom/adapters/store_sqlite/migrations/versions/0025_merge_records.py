"""Record who merged each pull request and whether auto-merge was armed."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

COLUMNS = (
    ("merged_at", sa.Text()),
    ("merged_by", sa.Text()),
    ("auto_merge_armed", sa.Boolean()),
    ("auto_merge_by", sa.Text()),
    ("auto_merge_at", sa.Text()),
)


def upgrade() -> None:
    for name, kind in COLUMNS:
        op.add_column("github_pull_requests", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(COLUMNS):
        op.drop_column("github_pull_requests", name)
