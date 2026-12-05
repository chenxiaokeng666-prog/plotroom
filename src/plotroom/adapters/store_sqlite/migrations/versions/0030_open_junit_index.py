"""Index the check rows that hold an open JUnit lookup, and pull requests by head.

A head no pull request reads again is found by its open lookups, among its listed checks or the
failures kept from earlier reads. The first index holds only those rows, so finding them costs
what is open, not what is stored. The second answers whether a pull request still reads a head.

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
          OR instr(attributes, '"junit_state": "deferred"') > 0
          OR instr(attributes, '"junit_state": "retry_deferred"') > 0
          OR instr(attributes, '"junit_state": "pending"') > 0
          OR instr(attributes, '"junit_state": "unavailable"') > 0
        )
        """
    )
    # Whether a pull request still reads such a head is asked by the head.
    op.create_index("ix_github_pull_head", "github_pull_requests", ["repository", "head_sha"])


def downgrade() -> None:
    op.drop_index("ix_github_pull_head", table_name="github_pull_requests")
    op.execute("DROP INDEX github_checks_open_junit")
