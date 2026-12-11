"""Persistent lane lifecycle and worker ownership."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from plotroom.core.checklists import (
    ARCHIVE_PROPOSAL,
    CHECKLIST_DROPPED,
    Checklist,
    FollowUpStep,
    HeadMove,
    activate_checklist,
    carried_forward,
    complete_checklist_step,
    complete_follow_up_step,
    declare_checklist,
    drop_checklist,
    find_step,
    invalidate_checklist,
    propose_lane_archive,
    step_selector,
)
from plotroom.core.events import FieldSpec, LedgerError, NewEvent, format_time
from plotroom.core.issue_refs import issue_key
from plotroom.core.lane_binding import overlapping_keys
from plotroom.core.merge_lane import branch_belongs_to, owning_lane
from plotroom.core.merge_notices import retire_merge_notices
from plotroom.core.roles import OwnershipView
from plotroom.core.run_reports import validate_identity
from plotroom.core.work_items import refresh_idle_workers

if TYPE_CHECKING:
    from plotroom.core.actions import Action
    from plotroom.core.github import PullRequest
    from plotroom.core.unit_of_work import UnitOfWork

LANE_WAITING = "lane_waiting"
LANE_BRANCH_CHANGED = "core.lane_branch_changed"
LANE_BRANCH_FIELDS = (FieldSpec("lane", "str"), FieldSpec("from", "str"), FieldSpec("to", "str"))
LANE_WAITING_CLEARED = "core.lane_waiting_cleared"
LANE_WAITING_CLEARED_FIELDS = (
    FieldSpec("lane", "str"),
    FieldSpec("pr", "int"),
    FieldSpec("waiting_on", "str"),
)
PROJECTION_REFUSAL = "the PR and head must match the open GitHub projection"


class ProjectionRefusal(LedgerError):
    """``lane_ready`` or ``checklist_done`` refused because of what the projection holds."""

    def __init__(self, message: str) -> None:
        super().__init__("conflict", message)


class HeadNotProjected(ProjectionRefusal):
    """The projection lacks the given head: it holds another one for the PR, or has no row for it.

    The projection trails a push by up to a poll, so the head given may be right. The ledger
    asks GitHub, outside the transaction, and accepts only what that read confirms. ``mismatch``
    is true when the projection holds the PR at another head. ``version`` is that row's version,
    or None with no row. ``supersedes`` names the lane whose checklist the call replaces. A PR on
    ``branch``, or on a branch that matches ``branch_pattern``, is the lane's.
    """

    def __init__(
        self,
        message: str,
        *,
        repository: str,
        branch: str,
        pr: int,
        given: str,
        mismatch: bool,
        version: int | None,
        supersedes: str | None,
        branch_pattern: str | None = None,
    ) -> None:
        super().__init__(message)
        self.repository = repository
        self.branch = branch
        self.branch_pattern = branch_pattern
        self.pr = pr
        self.given = given
        self.mismatch = mismatch
        self.version = version
        self.supersedes = supersedes


class MergeNotProjected(ProjectionRefusal):
    """A step close on a lane whose checklist waits for a merge the projection has not seen.

    The projection trails a merge by up to a poll. The ledger asks GitHub, outside the
    transaction, and activates the checklist only on what that read confirms: the PR merged at
    the checklist's head. ``version`` is the PR row's version, or None with no row.
    """

    def __init__(
        self,
        message: str,
        *,
        repository: str,
        branch: str,
        pr: int,
        head: str,
        version: int | None,
    ) -> None:
        super().__init__(message)
        self.repository = repository
        self.branch = branch
        self.pr = pr
        self.head = head
        self.version = version


@dataclass(frozen=True)
class Lane:
    id: str
    worker: str
    work_items: tuple[str, ...]
    branch: str
    state: str = "active"
    waiting_on: str | None = None
    pr: int | None = None
    head_sha: str | None = None
    branch_pattern: str | None = None
    checklist: Checklist | None = None
    imported_channel: str | None = None
    imported_trigger_id: str | None = None
    merged_pr: int | None = None  # on the board: the merged PR whose checklist the lane holds
    follow_up_steps: tuple[FollowUpStep, ...] = ()

    def with_checklist(self, checklist: Checklist | None) -> Lane:
        if checklist is None or checklist.state == "invalidated":
            return self
        return replace(
            self,
            checklist=checklist,
            state="ready" if checklist.state == "pending" else self.state,
            pr=checklist.pr,
            head_sha=checklist.head_sha,
        )

    def render(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "worker": self.worker,
            "work_items": list(self.work_items),
            "branch": self.branch,
            "state": self.state,
            "waiting_on": self.waiting_on,
            "pr": self.pr,
            "head_sha": self.head_sha,
            "branch_pattern": self.branch_pattern,
        }
        if self.merged_pr is not None:
            result["merged_pr"] = self.merged_pr
        if self.checklist is not None:
            result["checklist"] = self.checklist.render()
        if self.follow_up_steps:
            result["follow_up_steps"] = [step.render() for step in self.follow_up_steps]
        if self.imported_channel is not None:
            result["imported_channel"] = self.imported_channel
        if self.imported_trigger_id is not None:
            result["imported_trigger_id"] = self.imported_trigger_id
        return result


def with_projected_pr(lane: Lane, number: int | None, head_sha: str | None) -> Lane:
    state = lane.state
    if state == "ready" and (number is None or (number, head_sha) != (lane.pr, lane.head_sha)):
        state = "active"
    return replace(lane, state=state, pr=number, head_sha=head_sha)


async def infer_lane(
    uow: UnitOfWork, *, worker: str | None = None, branch: str | None = None
) -> str | None:
    """Resolve an upstream binding against the current lane in the input transaction.

    A worker names a lane only while it holds exactly one.
    """
    if worker is not None:
        lanes = await uow.worker_lanes(worker)
        return lanes[0].id if len(lanes) == 1 else None
    lane = await branch_owner(uow, branch) if branch is not None else None
    return lane.id if lane is not None else None


async def branch_owner(uow: UnitOfWork, branch: str) -> Lane | None:
    """The current lane a branch belongs to (see ``owner_of_branch``)."""
    return owner_of_branch(await uow.active_lanes(), branch)


def owner_of_branch(lanes: Iterable[Lane], branch: str) -> Lane | None:
    """The one current lane keyed to the branch exactly, else the one lane whose
    ``branch_pattern`` matches it, as the merge gate reads a pattern. None when no lane, or more
    than one, can claim it."""
    current = [lane for lane in lanes if lane.state != "archived"]
    exact = [lane for lane in current if lane.branch == branch]
    if exact:
        return exact[0] if len(exact) == 1 else None
    matches = [
        lane
        for lane in current
        if lane.branch_pattern is not None and branch_belongs_to(lane, branch)
    ]
    return matches[0] if len(matches) == 1 else None


async def holds_lane(uow: UnitOfWork, worker: str, lane_id: str) -> bool:
    """Whether the lane is an open one of the worker's, however many it holds."""
    lane = await uow.find_lane(lane_id)
    return lane is not None and lane.worker == worker and lane.state != "archived"


async def owns_lane(view: OwnershipView, args: dict[str, Any]) -> bool:
    """Whether the worker owns the target lane. A scoped session that is bound to another lane,
    or to none, is refused here so that the reason reaches the caller."""
    scope = view.scope
    if scope is not None and scope.lane != args["lane"]:
        only = "" if scope.lane is None else ", so it may act on that lane only"
        raise LedgerError("forbidden", scope.reason + only)
    lane = await view.find_lane(args["lane"])
    return lane is not None and view.role == f"worker:{lane.worker}"


async def owns_run(view: OwnershipView, args: dict[str, Any]) -> bool:
    """``owns_lane``, and a scoped session also reports no run budgeted to another lane: the
    first report of a run takes its id, so it would shut that lane out of its own run."""
    owned = await owns_lane(view, args)
    if owned and view.scope is not None:
        validate_identity(args["run_id"], "run_id")
        budget = await view.find_budget(args["run_id"])
        if budget is not None and budget.lane != args["lane"]:
            raise LedgerError("forbidden", f"{view.scope.reason}, and the run is another lane's")
    return owned


async def start_lane(
    uow: UnitOfWork,
    args: dict[str, Any],
    *,
    workers: frozenset[str],
    imported_channel: str | None = None,
    imported_trigger_id: str | None = None,
    refresh_idle: bool = True,
    repository: str | None = None,
) -> dict[str, Any]:
    lane_id: str = args["lane"]
    worker: str = args["worker"]
    branch: str = args["branch"]
    branch_pattern: str | None = args.get("branch_pattern")
    work_items: list[Any] = args["work_items"]
    if worker not in workers:
        raise LedgerError("invalid", "worker is not configured for this project")
    if not lane_id.strip() or len(lane_id.encode()) > 128 or not branch.strip():
        raise LedgerError("invalid", "lane must be 1-128 UTF-8 bytes and branch must be non-empty")
    if branch_pattern is not None and not branch_pattern.strip():
        raise LedgerError("invalid", "branch_pattern must be non-empty when supplied")
    if not all(isinstance(item, str) and item.strip() for item in work_items):
        raise LedgerError("invalid", "work_items must contain non-empty strings")
    if await uow.find_lane(lane_id) is not None:
        raise LedgerError("conflict", "lane id already exists")
    lane = Lane(
        lane_id,
        worker,
        tuple(work_items),
        branch,
        branch_pattern=branch_pattern,
        imported_channel=imported_channel,
        imported_trigger_id=imported_trigger_id,
    )
    # A worker's sessions are told apart by branch, so its lanes' branch keys cannot meet.
    for held in await uow.worker_lanes(worker):
        if (keys := overlapping_keys(held, lane)) is not None:
            raise LedgerError(
                "conflict",
                f"worker already has a lane for that branch: {keys[1]!r} and {keys[0]!r} of lane "
                f"{held.id!r} can match the same branch",
            )
    if work_items and (held := await _held_items(uow, work_items, repository)):
        raise LedgerError(
            "conflict",
            f"work items are already assigned: {', '.join(held)}; a lane releases its items when "
            "it is archived, or when its PR has merged and its checklist has no open steps (a "
            "lane with no checklist keeps them until it is archived)",
        )
    await uow.save_lane(lane)
    uow.pull_overlaps_changed()
    if refresh_idle:
        await refresh_idle_workers(uow, workers)
    return lane.render()


async def lane_finished(uow: UnitOfWork, lane_id: str) -> bool:
    """Whether the lane's work is done: its PR merged (its checklist is active) and no step of
    its checklist is open. Such a lane no longer holds its work items for a new lane."""
    checklist = await uow.find_checklist(lane_id)
    return checklist is not None and checklist.finished


async def _held_items(
    uow: UnitOfWork, work_items: list[str], repository: str | None = None
) -> list[str]:
    """Each asked item a lane that is not finished holds, with that lane, as ``'item' (lane
    'id')``. ``#42`` and ``owner/repository#42`` name the same issue of this project."""
    holders: dict[str, list[str]] = {}
    for item, lanes in (await uow.work_item_holders()).items():
        holders.setdefault(issue_key(repository, item), []).extend(lanes)
    asked = {
        item: tuple(dict.fromkeys(holders.get(issue_key(repository, item), ())))
        for item in work_items
    }
    # Each holding lane's checklist is read once, however many asked items it holds.
    distinct = dict.fromkeys(lane for lanes in asked.values() for lane in lanes)
    finished = {lane: await lane_finished(uow, lane) for lane in distinct}
    return [
        f"{item!r} (lane {lane!r})"
        for item, lanes in asked.items()
        for lane in lanes
        if not finished[lane]
    ]


async def _current(uow: UnitOfWork, lane_id: str) -> Lane:
    lane = await uow.find_lane(lane_id)
    if lane is None:
        raise LedgerError("not_found", "lane not found")
    if lane.state == "archived":
        raise LedgerError("conflict", "lane is archived")
    return lane


async def _save(uow: UnitOfWork, lane: Lane) -> dict[str, Any]:
    await uow.save_lane(lane)
    if lane.waiting_on == "orchestrator":
        await uow.raise_item(LANE_WAITING, lane.id, "orchestrator", lane.render())
    else:
        await uow.clear_item(LANE_WAITING, lane.id)
    return lane.render()


async def update_lane(uow: UnitOfWork, args: dict[str, Any]) -> dict[str, Any]:
    lane = await _current(uow, args["lane"])
    return await _save(uow, replace(lane, waiting_on=args["waiting_on"] or None))


async def ready_lane(
    uow: UnitOfWork, args: dict[str, Any], *, repository: str | None
) -> dict[str, Any]:
    lane = await _current(uow, args["lane"])
    if not 0 < args["pr"] <= 2**63 - 1 or not args["head_sha"].strip():
        raise LedgerError("invalid", "pr must be positive and head_sha must be non-empty")
    if repository is not None:
        branch = await _ready_branch(uow, repository, lane, args["pr"])
        pr = await uow.open_branch_pull(repository, branch)
        if pr is None or pr.number != args["pr"] or pr.head_sha != args["head_sha"]:
            raise await _projection_mismatch(uow, repository, lane, args, pr, branch)
        if branch != lane.branch:  # bound to the PR's exact branch from now on
            lane = await rebind_lane(uow, lane, branch)
    await declare_checklist(uow, lane, repository, args)
    await uow.clear_item(ARCHIVE_PROPOSAL, lane.id)  # proposed for the work before this
    if lane.branch_pattern is not None:
        uow.pull_overlaps_changed()
    return await _save(
        uow,
        replace(
            lane,
            state="ready",
            waiting_on=None,
            pr=args["pr"],
            head_sha=args["head_sha"],
            branch_pattern=None,
        ),
    )


async def _ready_branch(uow: UnitOfWork, repository: str, lane: Lane, number: int) -> str:
    """The branch a ``lane_ready`` for PR ``number`` binds: the lane's own, or the PR's branch
    when the projection holds the PR on another branch that matches the lane's pattern."""
    held = await uow.pull_request(repository, number)
    if (
        lane.branch_pattern is not None
        and held is not None
        and held.branch != lane.branch
        and held.head_repository == repository
        and branch_belongs_to(lane, held.branch)
    ):
        return held.branch
    return lane.branch


def _branch_rule(lane: Lane) -> str:
    rule = f"the lane's branch {lane.branch}"
    return rule if lane.branch_pattern is None else f"{rule} or its pattern {lane.branch_pattern}"


async def rebind_lane(uow: UnitOfWork, lane: Lane, branch: str) -> Lane:
    """Bind the lane to ``branch`` instead of its current branch, and record the change.

    A pending checklist on the old branch no longer matches, so it is invalidated and a ready
    lane is active again. Another open lane bound to that exact branch refuses the change.
    """
    for other in await uow.branch_lanes(branch):
        if other.id != lane.id:
            raise LedgerError(
                "conflict", f"lane {other.id!r} is already bound to branch {branch!r}"
            )
    # The pattern does not change and the branch matches it, so the worker's other lanes cannot
    # match the branch: lane_start refused any lane whose keys could meet the pattern.
    moved = replace(lane, branch=branch)
    await invalidate_checklist(uow, await uow.find_checklist(lane.id))
    if moved.state == "ready":
        moved = replace(moved, state="active", pr=None, head_sha=None)
    await _save(uow, moved)
    uow.pull_overlaps_changed()
    from plotroom.core.unit_of_work import new_event_id  # it imports this module

    await uow.append(
        NewEvent(
            "core",
            LANE_BRANCH_CHANGED,
            f"{lane.id}:{new_event_id()}",
            {"lane": lane.id, "from": lane.branch, "to": branch},
            lane_id=lane.id,
        )
    )
    return moved


async def set_lane_branch(uow: UnitOfWork, args: dict[str, Any]) -> dict[str, Any]:
    """The orchestrator binds a lane to another branch that matches its pattern."""
    lane = await _current(uow, args["lane"])
    branch: str = args["branch"]
    if not branch.strip():
        raise LedgerError("invalid", "branch must be non-empty")
    if lane.branch_pattern is None:
        raise LedgerError(
            "conflict", "the lane has no branch_pattern, so its branch can only be the one it has"
        )
    if not branch_belongs_to(lane, branch):
        raise LedgerError(
            "conflict",
            f"branch {branch!r} does not match the lane's pattern {lane.branch_pattern!r}",
        )
    if branch == lane.branch:
        return lane.render()
    return (await rebind_lane(uow, lane, branch)).render()


async def _clear_waiting_after_merge(uow: UnitOfWork, lane: Lane, pull: PullRequest) -> Lane:
    if lane.waiting_on is None:
        return lane
    await uow.append(
        NewEvent(
            "core",
            LANE_WAITING_CLEARED,
            f"{lane.id}:{pull.repository}#{pull.number}",
            {"lane": lane.id, "pr": pull.number, "waiting_on": lane.waiting_on},
            lane_id=lane.id,
        )
    )
    return replace(lane, waiting_on=None)


async def _was_waiting_for_pull(uow: UnitOfWork, lane: Lane, pull: PullRequest) -> bool:
    """An active lane can still carry a note set while this PR was ready."""
    if lane.waiting_on is None:
        return False
    note = await uow.latest_event("core.lane_update", fields={"args.lane": lane.id})
    if note is None:
        return False
    result = note.fields["result"]
    return (
        result["state"] == "ready"
        and result["pr"] == pull.number
        and result["branch"] == pull.branch
        and result["waiting_on"] == lane.waiting_on
    )


async def reconcile_active_lane_merge(uow: UnitOfWork, pull: PullRequest) -> None:
    """Handle a live merge with a unique owner that is not currently ready."""
    if pull.head_repository != pull.repository:
        return
    lanes = await uow.active_lanes()
    lane = owning_lane(pull, lanes)
    if lane is None or lane.state != "active":
        return
    updated = lane
    if await _was_waiting_for_pull(uow, lane, pull):
        updated = await _clear_waiting_after_merge(uow, lane, pull)
    # An exact key may sit outside its lane's own pattern. Honor that reservation too.
    if (
        lane.branch_pattern is not None
        and pull.branch != lane.branch
        and not any(other.branch == pull.branch for other in lanes)
    ):
        updated = await rebind_lane(uow, updated, pull.branch)
    if updated.branch == pull.branch:
        updated = replace(updated, branch_pattern=None)
    if updated != lane:
        await _save(uow, updated)


async def _projection_mismatch(
    uow: UnitOfWork,
    repository: str,
    lane: Lane,
    args: dict[str, Any],
    open_pull: PullRequest | None,
    branch: str,
) -> LedgerError:
    """The refusal, saying what the projection holds for the PR and as of when."""
    from plotroom.core.github import PULL_REQUESTS

    cursor = await uow.fetch_cursor(repository, PULL_REQUESTS)
    number, given = args["pr"], args["head_sha"]
    held = await uow.pull_request(repository, number)
    as_of = cursor.as_of if cursor is not None else held.as_of if held is not None else None
    when = f" as of {as_of}" if as_of is not None else ""
    on = (
        "the lane's branch"
        if branch == lane.branch
        else f"branch {branch}, which its pattern matches"
    )
    lacking = partial(
        HeadNotProjected,
        repository=repository,
        branch=branch,
        branch_pattern=lane.branch_pattern,
        pr=number,
        given=given,
        version=held.version if held is not None else None,
        supersedes=lane.id if "checklist" in args else None,
    )
    if held is None:
        seen = f"the projection has no PR #{number}{when}"
        if cursor is not None:  # before the first list poll ends, a missing row says nothing
            return lacking(f"{PROJECTION_REFUSAL}: {seen}", mismatch=False)
    elif held.state != "open":
        seen = f"the projection holds PR #{number} as {held.state}{when}"
    elif open_pull is not None and open_pull.number != number:
        seen = f"the projection holds PR #{open_pull.number} on {on}{when}, not #{number}"
    elif held.head_repository != repository:
        seen = f"the projection holds PR #{number} from another repository{when}"
    elif held.branch != branch:
        seen = (
            f"the projection holds PR #{number} on branch {held.branch}{when}, which is not "
            f"{_branch_rule(lane)}"
        )
    elif open_pull is None:
        seen = f"the projection has no single open PR on {on}{when}"
    else:
        message = (
            f"{PROJECTION_REFUSAL}: the projection holds head {held.head_sha} for PR #{number}"
            f"{when}, not the given {given}"
        )
        return lacking(message, mismatch=True)
    return ProjectionRefusal(f"{PROJECTION_REFUSAL}: {seen}")


async def refresh_ready_lanes(
    uow: UnitOfWork, repository: str, branch: str, merges: frozenset[HeadMove] = frozenset()
) -> None:
    """Follow the projection in the branch's ready lanes.

    ``merges`` are the head moves confirmed to only merge the default branch; see
    ``carried_forward``.
    """
    lanes = await uow.branch_lanes(branch)
    for lane in lanes:
        if lane.state != "ready":
            continue
        checklist = await uow.find_checklist(lane.id)
        if checklist is not None and checklist.state == "pending":
            if checklist.repository != repository:
                continue
            projected = await uow.pull_request(repository, checklist.pr)
            if (moved := carried_forward(checklist, projected, merges)) is not None:
                checklist, lane = moved, replace(lane, pr=moved.pr, head_sha=moved.head_sha)
                await uow.save_checklist(checklist)
                await _save(uow, lane)
            state = (
                projected.state if projected is not None and checklist.matches(projected) else None
            )
            if state == "open":
                continue
            if state == "merged" and projected is not None:
                await activate_checklist(uow, checklist, projected)
            else:
                await drop_checklist(uow, checklist, projected)
        else:
            if len(lanes) != 1:
                continue  # The legacy lane binding requires an unambiguous branch.
            pr = await uow.open_branch_pull(repository, branch)
            if pr is not None and (pr.number, pr.head_sha) == (lane.pr, lane.head_sha):
                continue
            projected = (
                await uow.pull_request(repository, lane.pr)
                if lane.waiting_on is not None and lane.pr is not None
                else None
            )
        if (
            projected is not None
            and projected.state == "merged"
            and projected.branch == branch
            and projected.head_repository == repository
        ):
            lane = await _clear_waiting_after_merge(uow, lane, projected)
        await _save(uow, replace(lane, state="active", pr=None, head_sha=None))


async def archive_lane(
    uow: UnitOfWork, args: dict[str, Any], *, workers: frozenset[str]
) -> dict[str, Any]:
    lane = await _current(uow, args["lane"])
    checklist = await uow.find_checklist(lane.id)
    if checklist is not None and checklist.state == "active" and (steps := checklist.open_steps()):
        names = ", ".join(repr(step.step) for step in steps)
        raise LedgerError("conflict", f"the lane has open checklist steps: {names}")
    follow_ups = await uow.follow_up_steps(lane.id)
    if names := ", ".join(repr(step.step) for step in follow_ups if step.completion_ref is None):
        raise LedgerError("conflict", f"the lane has open follow-up steps: {names}")
    await invalidate_checklist(uow, checklist)
    result = await _save(uow, replace(lane, state="archived", waiting_on=None))
    await uow.retire_stale_outbox()
    await uow.delete_claims(lane.id)
    await uow.clear_item(ARCHIVE_PROPOSAL, lane.id)
    await uow.clear_item(CHECKLIST_DROPPED, lane.id)
    await retire_merge_notices(uow)
    await refresh_idle_workers(uow, workers)
    return result


async def checklist_done(
    uow: UnitOfWork, args: dict[str, Any], *, repository: str | None = None
) -> dict[str, Any]:
    name, step_id = step_selector(args, "checklist_done")
    lane = await _current(uow, args["lane"])
    if (follow_up_id := args.get("follow_up_id")) is not None:
        return await complete_follow_up_step(uow, lane.id, follow_up_id, args.get("ref"))
    checklist = await uow.find_checklist(lane.id)
    if (
        checklist is None
        or checklist.state == "invalidated"
        or (checklist.state == "pending" and repository is None)
    ):
        raise LedgerError("conflict", "the lane has no active checklist")
    if (ref := args.get("ref")) is not None and not ref.strip():
        raise LedgerError("invalid", "completion ref must be non-empty")
    step = find_step(checklist, name, step_id)
    if checklist.state == "pending":
        # The steps open when the PR merges; the ledger asks GitHub whether it already has. A
        # close that would fail anyway is refused first, without spending a read.
        from plotroom.core.github import PULL_REQUESTS

        held = await uow.pull_request(checklist.repository, checklist.pr)
        cursor = await uow.fetch_cursor(checklist.repository, PULL_REQUESTS)
        as_of = cursor.as_of if cursor is not None else held.as_of if held is not None else None
        seen = "has no row for it" if held is None else f"holds it as {held.state}"
        when = f" as of {as_of}" if as_of is not None else ""
        raise MergeNotProjected(
            f"the lane has no active checklist: its steps open when PR #{checklist.pr} merges, "
            f"and the projection {seen}{when}",
            repository=checklist.repository,
            branch=checklist.branch,
            pr=checklist.pr,
            head=checklist.head_sha,
            version=held.version if held is not None else None,
        )
    result = await complete_checklist_step(uow, checklist, step, ref)
    if uow.merge_confirmed_live is not None:
        result["merge"] = "confirmed_live"
    return result


async def checklist_move(uow: UnitOfWork, args: dict[str, Any]) -> dict[str, Any]:
    name, step_id = step_selector(args, "checklist_move")
    source = await _current(uow, args["lane"])
    destination = await _current(uow, args["destination"])
    if source.id == destination.id:
        raise LedgerError("conflict", "the destination must be another lane")
    checklist = await uow.find_checklist(source.id)
    if checklist is None or checklist.state != "active":
        raise LedgerError("conflict", "the lane has no active checklist")
    step = find_step(checklist, name, step_id)
    if step.completion_ref is not None:
        raise LedgerError("conflict", "the checklist step is already closed")
    follow_up_id = f"follow_up_{uuid.uuid7()}"
    await uow.insert_follow_up_step(
        FollowUpStep(
            follow_up_id, destination.id, format_time(uow.now()), step.step, step.owner, step.ref
        )
    )
    proposal = await uow.active_item(ARCHIVE_PROPOSAL, destination.id)
    if proposal is not None and proposal.state == "open":
        await propose_lane_archive(uow, destination.id)
    await complete_checklist_step(uow, checklist, step, f"follow_up:{follow_up_id}")
    return {
        "lane": source.id,
        "destination": destination.id,
        "source_step_id": checklist.step_id(step),
        "follow_up_id": follow_up_id,
    }


async def checklist_import(
    uow: UnitOfWork, args: dict[str, Any], *, repository: str | None
) -> dict[str, Any]:
    """Attach legacy post-merge work to the lane's complete, unambiguous projected PR."""
    lane = await _current(uow, args["lane"])
    pull = await uow.open_branch_pull(repository, lane.branch) if repository is not None else None
    if (
        pull is None
        or not pull.complete
        or pull.repository != pull.head_repository
        or not pull.head_sha.strip()
    ):
        raise LedgerError("conflict", "checklist import requires a complete open projected PR")
    current = await uow.find_checklist(lane.id)
    if current is not None:
        raise LedgerError("conflict", "the lane already has a checklist")
    await declare_checklist(
        uow,
        lane,
        repository,
        {"pr": pull.number, "head_sha": pull.head_sha, "checklist": args["rows"]},
    )
    await uow.save_lane(
        replace(lane, state="ready", pr=pull.number, head_sha=pull.head_sha, branch_pattern=None)
    )
    if lane.branch_pattern is not None:
        uow.pull_overlaps_changed()
    await uow.clear_item(ARCHIVE_PROPOSAL, lane.id)  # proposed for the work before this
    imported = await uow.find_checklist(lane.id)
    if imported is None:
        raise RuntimeError("a declared checklist must exist in the writer transaction")
    return imported.render()


async def mark_lane(uow: UnitOfWork, action: Action, *, repository: str | None) -> None:
    """Apply a system-owned mark using the normal current-lane and ready rules."""
    lane = await _current(uow, action.payload["lane"])
    state = action.payload["state"]
    if state == "active":
        await invalidate_checklist(uow, await uow.find_checklist(lane.id))
        await _save(uow, replace(lane, state="active"))
    elif state == "ready":
        pr, head = lane.pr, lane.head_sha
        if repository is not None and (pull := await uow.open_branch_pull(repository, lane.branch)):
            pr, head = pull.number, pull.head_sha
        if pr is None or head is None:
            raise LedgerError("conflict", "a ready lane requires a PR and head")
        await ready_lane(uow, {"lane": lane.id, "pr": pr, "head_sha": head}, repository=repository)
    else:
        raise LedgerError("invalid", "mark state must be active or ready")
    await uow.append(
        NewEvent(
            "core",
            "core.lane_marked",
            action.key,
            {"lane": lane.id, "state": state},
            lane_id=lane.id,
        )
    )
