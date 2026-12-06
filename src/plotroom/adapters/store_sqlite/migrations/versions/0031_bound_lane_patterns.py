"""Release old bound patterns and index acknowledgment receipts by time."""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        WITH patterned AS MATERIALIZED (
            SELECT id, branch, state, coalesce((
                SELECT max(seq) FROM events
                WHERE lane_id = lanes.id AND kind = 'core.lane_branch_changed'
            ), 0) AS move_seq
            FROM lanes WHERE branch_pattern IS NOT NULL
        )
        UPDATE lanes SET branch_pattern = NULL WHERE id IN (
            SELECT lane.id FROM patterned AS lane
            WHERE lane.state = 'ready'
            OR EXISTS (
                SELECT 1 FROM lane_checklists
                WHERE lane_checklists.lane = lane.id AND lane_checklists.branch = lane.branch
                  AND lane.move_seq = 0
            )
            OR EXISTS (
                SELECT 1 FROM events
                WHERE kind IN ('core.lane_ready', 'core.checklist_import') AND seq > lane.move_seq
                  AND json_extract(fields, '$.args.lane') = lane.id
            )
            OR EXISTS (
                SELECT 1 FROM events
                WHERE lane_id = lane.id AND kind = 'core.lane_marked' AND seq > lane.move_seq
                  AND json_extract(fields, '$.state') = 'ready'
            )
            OR EXISTS (
                SELECT 1 FROM events AS merged
                WHERE merged.lane_id = lane.id AND merged.kind = 'github.pr_merged'
                  AND merged.seq > lane.move_seq
                  AND json_extract(merged.fields, '$.branch') = lane.branch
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
    op.execute("""
        CREATE INDEX ix_acknowledgment_receipt_time ON events (observed_at)
        WHERE source = 'core' AND kind IN ('core.ack', 'core.ack_kind')
    """)


def downgrade() -> None:
    op.drop_index("ix_acknowledgment_receipt_time", table_name="events")
