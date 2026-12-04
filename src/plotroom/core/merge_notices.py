"""The items that say a lane's PR merged, and closing them once the lane is archived.

Apart from ``lane_merge_notice``, which opens them, so that the lane board can close them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork

LANE_MERGE_UNROUTED = "lane_merge_unrouted"
# For a lane that no route reaches: its worker's one token serves several lane sessions.
LANE_MERGED = "lane_merged"


async def retire_merge_notices(uow: UnitOfWork) -> None:
    """Close the merge notices of lanes that are archived: nobody is left to tell."""
    for kind in (LANE_MERGE_UNROUTED, LANE_MERGED):
        for subject in sorted(await uow.active_item_subjects(kind)):
            item = await uow.active_item(kind, subject)
            if item is None:
                continue
            named = item.context.get("lane")
            if not isinstance(named, str):
                continue
            lane = await uow.find_lane(named)
            if lane is None or lane.state == "archived":
                await uow.retire_item(kind, subject)
