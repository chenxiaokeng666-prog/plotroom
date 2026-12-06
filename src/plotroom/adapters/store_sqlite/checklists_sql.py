"""SQLite persistence for a lane's checklist header and ordered steps."""

from dataclasses import asdict

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from plotroom.core.checklists import Checklist, ChecklistStep, FollowUpStep, ReminderStep

_HEADER = text("SELECT * FROM lane_checklists WHERE lane = :lane")
_STEPS = text("""
    SELECT step, owner, ref, completion_ref
    FROM lane_checklist_steps WHERE lane = :lane ORDER BY position
""")
_SAVE = text("""
    INSERT INTO lane_checklists (lane, version, repository, branch, pr, head_sha, state, merged_at)
    VALUES (:lane, :version, :repository, :branch, :pr, :head_sha, :state, :merged_at)
    ON CONFLICT (lane) DO UPDATE SET version = excluded.version,
        repository = excluded.repository, branch = excluded.branch, pr = excluded.pr,
        head_sha = excluded.head_sha, state = excluded.state,
        merged_at = coalesce(lane_checklists.merged_at, excluded.merged_at)
""")
_CLEAR_STEPS = text("DELETE FROM lane_checklist_steps WHERE lane = :lane")
_INSERT_STEP = text("""
    INSERT INTO lane_checklist_steps (lane, position, step, owner, ref, completion_ref)
    VALUES (:lane, :position, :step, :owner, :ref, :completion_ref)
""")
_COMPLETE_STEP = text("""
    UPDATE lane_checklist_steps SET completion_ref = :completion_ref
    WHERE lane = :lane AND step = :step AND completion_ref IS NULL
      AND EXISTS (
        SELECT 1 FROM lane_checklists
        WHERE lane = :lane AND version = :version AND state = 'active'
      )
    RETURNING step
""")
_FOLLOW_UPS = text("SELECT * FROM lane_follow_up_steps WHERE lane = :lane ORDER BY moved_at, id")
_FOLLOW_UP = text("SELECT * FROM lane_follow_up_steps WHERE lane = :lane AND id = :id")
_INSERT_FOLLOW_UP = text("""
    INSERT INTO lane_follow_up_steps (id, lane, moved_at, step, owner, ref, completion_ref)
    VALUES (:id, :lane, :moved_at, :step, :owner, :ref, :completion_ref)
""")
_COMPLETE_FOLLOW_UP = text("""
    UPDATE lane_follow_up_steps SET completion_ref = :completion_ref
    WHERE lane = :lane AND id = :id AND completion_ref IS NULL
""")
_REMINDER_STEPS = text("""
    SELECT steps.lane, steps.position + 1 AS id, steps.step, steps.owner, steps.ref
    FROM lane_checklist_steps AS steps
    JOIN lane_checklists AS checklist ON checklist.lane = steps.lane
    JOIN lanes ON lanes.id = steps.lane
    WHERE lanes.state != 'archived' AND checklist.state = 'active'
      AND checklist.merged_at <= :cutoff AND steps.completion_ref IS NULL
    UNION ALL
    SELECT steps.lane, steps.id, steps.step, steps.owner, steps.ref
    FROM lane_follow_up_steps AS steps JOIN lanes ON lanes.id = steps.lane
    WHERE lanes.state != 'archived' AND steps.moved_at <= :cutoff AND steps.completion_ref IS NULL
    ORDER BY lane, id
""")


async def find_checklist(connection: AsyncConnection, lane: str) -> Checklist | None:
    keys = {"lane": lane}
    header = (await connection.execute(_HEADER, keys)).mappings().first()
    if header is None:
        return None
    rows = (await connection.execute(_STEPS, keys)).mappings()
    steps = tuple(ChecklistStep(**row) for row in rows)
    return Checklist(**header, steps=steps)


async def save_checklist(connection: AsyncConnection, checklist: Checklist) -> None:
    keys = {
        "lane": checklist.lane,
        "version": checklist.version,
        "repository": checklist.repository,
        "branch": checklist.branch,
        "pr": checklist.pr,
        "head_sha": checklist.head_sha,
        "state": checklist.state,
        "merged_at": checklist.merged_at,
    }
    await connection.execute(_SAVE, keys)
    await connection.execute(_CLEAR_STEPS, {"lane": checklist.lane})
    if checklist.steps:
        await connection.execute(
            _INSERT_STEP,
            [
                {"lane": checklist.lane, "position": position, **asdict(step)}
                for position, step in enumerate(checklist.steps)
            ],
        )


async def set_checklist_step_completion(
    connection: AsyncConnection, lane: str, version: int, step: str, completion_ref: str
) -> bool:
    result = await connection.execute(
        _COMPLETE_STEP,
        {"lane": lane, "version": version, "step": step, "completion_ref": completion_ref},
    )
    return result.scalar_one_or_none() is not None


async def follow_up_steps(connection: AsyncConnection, lane: str) -> tuple[FollowUpStep, ...]:
    rows = (await connection.execute(_FOLLOW_UPS, {"lane": lane})).mappings()
    return tuple(FollowUpStep(**row) for row in rows)


async def find_follow_up_step(
    connection: AsyncConnection, lane: str, step_id: str
) -> FollowUpStep | None:
    row = (await connection.execute(_FOLLOW_UP, {"lane": lane, "id": step_id})).mappings().first()
    return FollowUpStep(**row) if row is not None else None


async def insert_follow_up_step(connection: AsyncConnection, step: FollowUpStep) -> None:
    await connection.execute(_INSERT_FOLLOW_UP, asdict(step))


async def set_follow_up_completion(
    connection: AsyncConnection, lane: str, step_id: str, completion_ref: str
) -> None:
    await connection.execute(
        _COMPLETE_FOLLOW_UP, {"lane": lane, "id": step_id, "completion_ref": completion_ref}
    )


async def reminder_steps(connection: AsyncConnection, cutoff: str) -> tuple[ReminderStep, ...]:
    rows = (await connection.execute(_REMINDER_STEPS, {"cutoff": cutoff})).mappings()
    return tuple(ReminderStep(**row) for row in rows)
