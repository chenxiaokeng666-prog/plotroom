"""Keep each pull request's title so one call can list the project's pull requests."""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("github_pull_requests", sa.Column("title", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("github_pull_requests", "title")
