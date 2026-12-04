"""Tell a lane's worker once, through a channel that reaches it, that the lane's PR merged."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from plotroom.core.checklists import CHECKLIST_DROPPED, propose_lane_archive
from plotroom.core.events import Event
from plotroom.core.merge_lane import lane_matches_branch, owning_lane
from plotroom.core.merge_notices import LANE_MERGE_UNROUTED, LANE_MERGED
from plotroom.core.next_items import ItemKind
from plotroom.core.trigger_actions import SEND

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from plotroom.core.github import PullRequest
    from plotroom.core.lanes import Lane
    from plotroom.core.trigger_actions import DeliveryRoute
    from plotroom.core.unit_of_work import UnitOfWork

LANE_MERGE_UNROUTED_ITEM = ItemKind(
    LANE_MERGE_UNROUTED,
    10,
    False,
    (
        "Tell the worker its PR merged",
        "Add a switchboard_address or claude_session for the worker so later merges reach it",
    ),
)
LANE_MERGED_ITEM = ItemKind(LANE_MERGED, 10, False, ("Run the lane's post-merge steps",))


async def lane_for_merged_pull(uow: UnitOfWork, pull: PullRequest) -> Lane | None:
    """The current lane that owns the PR, by the same rule the merge gate uses for its lane."""
    lane = owning_lane(pull, await uow.active_lanes())
    return lane if lane is not None and lane.state != "archived" else None


def merge_message(lane: Lane, pull: PullRequest, merge_sha: str) -> str:
    return f"Pull request #{pull.number} of lane {lane.id} merged as {merge_sha}."


async def notify_lane_merged(
    uow: UnitOfWork,
    pull: PullRequest,
    observed: Event,
    merge_sha: str,
    routes: Mapping[str, DeliveryRoute],
    shared_workers: Collection[str] = (),
) -> None:
    """Queue one send for the lane's worker, or open an item when no route reaches the lane.

    Called only when the merge observation is first recorded, so a restart or a repeated poll
    cannot queue a second message: the action key comes from the observation event.
    """
    lane = await lane_for_merged_pull(uow, pull)
    if lane is None:
        return
    await _propose_archive(uow, lane, pull)
    text = merge_message(lane, pull, merge_sha)
    if lane.worker in routes:
        payload: dict[str, Any] = {"worker": lane.worker, "text": text}
        await uow.enqueue_action(observed, SEND, payload, discriminator=lane.worker)
        return
    # A route names a worker. One shared by several lanes is told through an item that names the
    # lane, which that lane's session reads and acknowledges.
    shared = lane.worker in shared_workers or len(await uow.worker_lanes(lane.worker)) > 1
    await uow.raise_item(
        LANE_MERGED if shared else LANE_MERGE_UNROUTED,
        f"{pull.repository}#{pull.number}@{merge_sha}",
        f"worker:{lane.worker}" if shared else "orchestrator",
        {
            "repository": pull.repository,
            "number": pull.number,
            "lane": lane.id,
            "worker": lane.worker,
            "merge_sha": merge_sha,
            "text": text,
        },
    )


async def _propose_archive(uow: UnitOfWork, lane: Lane, pull: PullRequest) -> None:
    """Propose the lane's archive on a merge that no checklist will propose it for.

    A pending or open checklist proposes the archive itself when it empties, and a dropped one
    has steps still to be followed up. A lane that is ready with another PR, or has one open,
    has more work.
    """
    checklist = await uow.find_checklist(lane.id)
    if (
        (checklist is not None and checklist.state != "invalidated")
        or await uow.active_item(CHECKLIST_DROPPED, lane.id) is not None
        or (lane.state == "ready" and lane.pr != pull.number)
        or any(
            other.head_repository == other.repository and lane_matches_branch(lane, other.branch)
            for other in await uow.open_pulls(pull.repository)
        )
    ):
        return
    await propose_lane_archive(uow, lane.id)
