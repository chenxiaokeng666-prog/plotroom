"""Read merged PRs again whose JUnit reads were left open.

A merged PR is read once more after its merge and then left alone. Earlier versions left it
alone although a JUnit read of its head was still deferred or unavailable.

Revision ID: 0029
Revises: 0028
"""

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The mark of an open JUnit read: the detail pass reads these a few at a time, after any
    # newer merge, and marks them again.
    op.execute(
        """
        UPDATE github_fetch_cursors SET watermark = 'waiting-for-junit:0'
        WHERE EXISTS (
          SELECT 1 FROM github_pull_requests AS pr
          JOIN github_resources AS checks
            ON checks.repository = pr.repository AND checks.resource = 'checks'
           AND checks.scope = pr.head_sha
          WHERE pr.repository = github_fetch_cursors.repository
            AND github_fetch_cursors.resource = 'pull_details/' || pr.number
            AND pr.state = 'merged'
            AND (checks.records LIKE '%"junit_state"%')
        )
        """
    )


def downgrade() -> None:
    pass  # a changed mark is only a read to repeat
