"""Tell a lane's worker once, through its configured channel, that the lane's PR merged."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from plotroom.core.events import Event
from plotroom.core.next_items import ItemKind
from plotroom.core.trigger_actions import SEND

if TYPE_CHECKING:
    from collections.abc import Mapping

    from plotroom.core.github import PullRequest
    from plotroom.core.lanes import Lane
    from plotroom.core.trigger_actions import DeliveryRoute
    from plotroom.core.unit_of_work import UnitOfWork

LANE_MERGE_UNROUTED = "lane_merge_unrouted"
LANE_MERGE_UNROUTED_ITEM = ItemKind(
    LANE_MERGE_UNROUTED,
    10,
    False,
    (
        "Tell the worker its PR merged",
        "Add a switchboard_address or claude_session for the worker so later merges reach it",
    ),
)


async def lane_for_merged_pull(uow: UnitOfWork, pull: PullRequest) -> Lane | None:
    """The lane that owns the PR: the lane that named it ready, else the one on its branch."""
    for lane in await uow.active_lanes():
        if lane.pr == pull.number and lane.head_sha == pull.head_sha:
            return lane
    if pull.head_repository == pull.repository:
        return await uow.branch_lane(pull.branch)
    return None


def merge_message(lane: Lane, pull: PullRequest, merge_sha: str) -> str:
    return f"Pull request #{pull.number} of lane {lane.id} merged as {merge_sha}."


async def notify_lane_merged(
    uow: UnitOfWork,
    pull: PullRequest,
    observed: Event,
    merge_sha: str,
    routes: Mapping[str, DeliveryRoute],
) -> None:
    """Queue one send for the lane's worker, or open an item when the worker has no route.

    Called only when the merge observation is first recorded, so a restart or a repeated poll
    cannot queue a second message: the action key comes from the observation event.
    """
    lane = await lane_for_merged_pull(uow, pull)
    if lane is None:
        return
    text = merge_message(lane, pull, merge_sha)
    if lane.worker in routes:
        payload: dict[str, Any] = {"worker": lane.worker, "text": text}
        await uow.enqueue_action(observed, SEND, payload, discriminator=lane.worker)
        return
    await uow.raise_item(
        LANE_MERGE_UNROUTED,
        f"{pull.repository}#{pull.number}@{merge_sha}",
        "orchestrator",
        {
            "repository": pull.repository,
            "number": pull.number,
            "lane": lane.id,
            "worker": lane.worker,
            "merge_sha": merge_sha,
            "text": text,
        },
    )
