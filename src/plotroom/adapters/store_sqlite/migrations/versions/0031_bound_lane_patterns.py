"""Release old branch patterns where the ledger records the lane's exact PR."""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE lanes SET branch_pattern = NULL
        WHERE branch_pattern IS NOT NULL AND (
            state = 'ready' OR id IN (
                SELECT lane FROM lane_checklists
                UNION ALL
                SELECT json_extract(fields, '$.args.lane') FROM events
                WHERE kind = 'core.lane_ready'
                UNION ALL
                SELECT lane_id FROM events WHERE kind = 'core.lane_marked'
                AND json_extract(fields, '$.state') = 'ready'
            )
            OR EXISTS (
                SELECT 1 FROM events AS merged
                WHERE merged.lane_id = lanes.id AND merged.kind = 'github.pr_merged'
                  AND json_extract(merged.fields, '$.branch') = lanes.branch
                  AND EXISTS (
                    SELECT 1 FROM events AS opened
                    WHERE opened.lane_id = merged.lane_id AND opened.seq < merged.seq
                      AND opened.kind IN ('github.pr_opened', 'github.pr_reopened')
                      AND json_extract(opened.fields, '$.repository')
                        = json_extract(merged.fields, '$.repository')
                      AND json_extract(opened.fields, '$.number')
                        = json_extract(merged.fields, '$.number')
                  )
            )
        )
    """)


def downgrade() -> None:
    pass  # The original patterns are no longer needed, even on the prior schema.
