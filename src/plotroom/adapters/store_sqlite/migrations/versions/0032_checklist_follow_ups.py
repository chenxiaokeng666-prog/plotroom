"""Record checklist activation times and steps moved between lanes."""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("lane_checklists", sa.Column("merged_at", sa.Text()))
    connection = op.get_bind()
    results = connection.execute(
        sa.text("""
        SELECT checklist.lane, pull.merged_at, (
            SELECT min(events.observed_at) FROM events
            WHERE kind IN (
                'github.pr_merged', 'core.merge_observed', 'core.merge_observation_pending'
            )
              AND json_extract(fields, '$.repository') = checklist.repository
              AND json_extract(fields, '$.number') = checklist.pr
              AND json_extract(fields, '$.head_sha') = checklist.head_sha
              AND (
                  kind != 'github.pr_merged' OR json_extract(fields, '$.branch') = checklist.branch
              )
        ) AS observed_at
        FROM lane_checklists AS checklist
        LEFT JOIN github_pull_requests AS pull
          ON pull.repository = checklist.repository AND pull.number = checklist.pr
         AND pull.branch = checklist.branch AND pull.head_sha = checklist.head_sha
         AND pull.head_repository = checklist.repository AND pull.state = 'merged'
        WHERE checklist.state = 'active'
    """)
    ).all()
    for lane, merged_at, observed_at in results:
        if stamp := merged_at or observed_at:
            merged = datetime.fromisoformat(stamp).astimezone(UTC)
            connection.execute(
                sa.text("UPDATE lane_checklists SET merged_at = :stamp WHERE lane = :lane"),
                {
                    "lane": lane,
                    "stamp": merged.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                },
            )
    op.create_table(
        "lane_follow_up_steps",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("lane", sa.Text(), sa.ForeignKey("lanes.id"), nullable=False),
        sa.Column("moved_at", sa.Text(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("completion_ref", sa.Text()),
    )
    op.create_index("ix_lane_follow_up_steps_lane", "lane_follow_up_steps", ["lane"])
    op.create_index(
        "ix_active_checklist_merged_at",
        "lane_checklists",
        ["merged_at"],
        sqlite_where=sa.text("state = 'active'"),
    )
    op.create_index(
        "ix_open_checklist_steps_lane",
        "lane_checklist_steps",
        ["lane"],
        sqlite_where=sa.text("completion_ref IS NULL"),
    )
    op.create_index(
        "ix_open_follow_up_steps_moved_at",
        "lane_follow_up_steps",
        ["moved_at"],
        sqlite_where=sa.text("completion_ref IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_open_follow_up_steps_moved_at", table_name="lane_follow_up_steps")
    op.drop_index("ix_open_checklist_steps_lane", table_name="lane_checklist_steps")
    op.drop_index("ix_active_checklist_merged_at", table_name="lane_checklists")
    op.drop_index("ix_lane_follow_up_steps_lane", table_name="lane_follow_up_steps")
    op.drop_table("lane_follow_up_steps")
    op.drop_column("lane_checklists", "merged_at")
