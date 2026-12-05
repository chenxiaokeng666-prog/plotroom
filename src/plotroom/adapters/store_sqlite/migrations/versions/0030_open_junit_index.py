"""Index the check rows that hold an open JUnit lookup.

A head no pull request reads again is found by its open lookups. The index holds only those rows,
so finding them costs what is open, not what is stored.

Revision ID: 0030
Revises: 0029
"""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The unread-heads query repeats these terms, which is what lets SQLite use the index.
    op.execute(
        """
        CREATE INDEX github_checks_open_junit ON github_resources (repository, scope)
        WHERE resource = 'checks' AND (
          instr(records, '"junit_state": "deferred"') > 0
          OR instr(records, '"junit_state": "retry_deferred"') > 0
          OR instr(records, '"junit_state": "pending"') > 0
          OR instr(records, '"junit_state": "unavailable"') > 0
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX github_checks_open_junit")
