"""Typed READY checklists and their merge lifecycle."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, cast

from plotroom.core.events import FieldSpec, LedgerError, NewEvent, validate_fields

if TYPE_CHECKING:
    from plotroom.core.github import ObservedPull, PullRequest
    from plotroom.core.lanes import Lane
    from plotroom.core.unit_of_work import UnitOfWork

CHECKLIST_ARG = FieldSpec("checklist", "array", required=False)
ARCHIVE_PROPOSAL = "archive_lane"
CHECKLIST_DROPPED = "checklist_dropped"
CHECKLIST_EMPTY = "core.checklist_empty"
CHECKLIST_EMPTY_FIELDS = (FieldSpec("lane", "str"), FieldSpec("version", "int"))
_STEP_FIELDS = (FieldSpec("step", "str"), FieldSpec("owner", "str"), FieldSpec("ref", "str"))


@dataclass(frozen=True)
class ChecklistStep:
    step: str
    owner: str
    ref: str
    completion_ref: str | None = None


@dataclass(frozen=True)
class Checklist:
    lane: str
    version: int
    repository: str
    branch: str
    pr: int
    head_sha: str
    state: Literal["pending", "active", "invalidated"]
    steps: tuple[ChecklistStep, ...]

    def open_steps(self) -> tuple[ChecklistStep, ...]:
        return tuple(step for step in self.steps if step.completion_ref is None)

    def render(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "pr": self.pr,
            "head_sha": self.head_sha,
            "state": self.state,
            "steps": [asdict(step) for step in self.steps],
        }

    def matches(self, pull: PullRequest | None) -> bool:
        return (
            pull is not None
            and pull.complete
            and pull.repository == pull.head_repository == self.repository
            and (pull.branch, pull.number, pull.head_sha) == (self.branch, self.pr, self.head_sha)
        )


@dataclass(frozen=True)
class HeadMove:
    """A pending checklist's pull request seen at a head other than the checklist's."""

    pr: int
    before: str
    after: str


async def moved_checklist_heads(
    uow: UnitOfWork,
    repository: str,
    pulls: Iterable[ObservedPull],
    *,
    superseded: str | None = None,
) -> tuple[HeadMove, ...]:
    """The head moves these observations would put to the pending checklists of ready lanes.

    The ``superseded`` lane is left out: its checklist is being replaced.
    """
    heads = {
        (pull.branch, pull.number): pull.head_sha
        for pull in pulls
        if pull.state in ("open", "merged") and pull.head_repository == repository
    }
    branches = {branch for branch, _ in heads}
    if not heads:
        return ()
    moves: dict[HeadMove, None] = {}
    for lane in await uow.active_lanes():
        if lane.state != "ready" or lane.id == superseded or lane.branch not in branches:
            continue
        checklist = await uow.find_checklist(lane.id)
        if checklist is None or checklist.state != "pending" or checklist.repository != repository:
            continue
        head = heads.get((lane.branch, checklist.pr))
        if head is not None and head != checklist.head_sha:
            moves[HeadMove(checklist.pr, checklist.head_sha, head)] = None
    return tuple(moves)


def carried_forward(
    checklist: Checklist, pull: PullRequest | None, merges: frozenset[HeadMove]
) -> Checklist | None:
    """The checklist at the pull's new head, when that head only merges the default branch.

    ``merges`` holds the moves GitHub confirmed as such before this transaction. One applies only
    while the checklist is still at its old head and the pull is at its new one.
    """
    if (
        pull is None
        or pull.state not in ("open", "merged")
        or HeadMove(checklist.pr, checklist.head_sha, pull.head_sha) not in merges
    ):
        return None
    moved = replace(checklist, head_sha=pull.head_sha)
    return moved if moved.matches(pull) else None


async def drop_checklist(uow: UnitOfWork, checklist: Checklist, pull: PullRequest | None) -> None:
    """Invalidate a pending checklist its pull no longer matches; a moved head leaves an item."""
    await invalidate_checklist(uow, checklist)
    if pull is None or pull.head_sha == checklist.head_sha:
        return
    await uow.raise_item(
        CHECKLIST_DROPPED,
        checklist.lane,
        "orchestrator",
        {
            "lane": checklist.lane,
            "pr": checklist.pr,
            "head_sha": checklist.head_sha,
            "new_head_sha": pull.head_sha,
            "steps": [
                {"step": step.step, "owner": step.owner, "ref": step.ref}
                for step in checklist.steps
            ],
        },
    )


def _parse_steps(rows: list[Any]) -> tuple[ChecklistStep, ...]:
    steps: list[ChecklistStep] = []
    for row in rows:
        if not isinstance(row, dict):
            raise LedgerError("invalid", "checklist entries must contain step, owner and ref")
        fields = cast(dict[str, Any], row)
        validate_fields(_STEP_FIELDS, fields, "checklist entry")
        step = ChecklistStep(fields["step"], fields["owner"], fields["ref"])
        if not all(value.strip() for value in (step.step, step.owner, step.ref)):
            raise LedgerError("invalid", "checklist step, owner and ref must be non-empty")
        steps.append(step)
    if len({step.step for step in steps}) != len(steps):
        raise LedgerError("invalid", "checklist step names must be unique")
    return tuple(steps)


async def declare_checklist(
    uow: UnitOfWork, lane: Lane, repository: str | None, args: dict[str, Any]
) -> None:
    current = await uow.find_checklist(lane.id)
    if current is not None and current.state == "active":
        raise LedgerError("conflict", "the lane already has an active checklist")
    if "checklist" not in args:
        identity = (repository, lane.branch, args["pr"], args["head_sha"])
        if (
            current is not None
            and (current.repository, current.branch, current.pr, current.head_sha) != identity
        ):
            await invalidate_checklist(uow, current)
        return
    steps = _parse_steps(args["checklist"])
    if repository is None:
        raise LedgerError("conflict", "a READY checklist requires a GitHub projection")
    await uow.clear_item(CHECKLIST_DROPPED, lane.id)
    version = current.version if current is not None else 0
    pending = Checklist(
        lane.id, version, repository, lane.branch, args["pr"], args["head_sha"], "pending", steps
    )
    if pending != current:
        await uow.save_checklist(replace(pending, version=version + 1))


async def invalidate_checklist(uow: UnitOfWork, checklist: Checklist | None) -> None:
    if checklist is not None and checklist.state == "pending":
        await uow.save_checklist(replace(checklist, state="invalidated"))


async def activate_checklist(uow: UnitOfWork, checklist: Checklist) -> None:
    await uow.save_checklist(replace(checklist, state="active"))
    if not checklist.steps:
        await propose_lane_archive(uow, checklist.lane)


async def propose_lane_archive(uow: UnitOfWork, lane: str) -> None:
    context: dict[str, Any] = {"lane": lane}
    checklist = await uow.find_checklist(lane)
    if checklist is not None and checklist.state == "active" and not checklist.open_steps():
        # The checklist becoming actionable wakes an earlier snoozed proposal under the same ID.
        context["checklist_version"] = checklist.version
    await uow.raise_item(ARCHIVE_PROPOSAL, lane, "orchestrator", context)


async def complete_checklist_step(
    uow: UnitOfWork, lane: str, name: str, completion_ref: str | None
) -> dict[str, Any]:
    checklist = await uow.find_checklist(lane)
    if checklist is None or checklist.state != "active":
        raise LedgerError("conflict", "the lane has no active checklist")
    if completion_ref is not None and not completion_ref.strip():
        raise LedgerError("invalid", "completion ref must be non-empty")
    for step in checklist.steps:
        if step.step != name:
            continue
        if step.completion_ref is not None:
            return {"changed": False, **asdict(step)}
        ref = completion_ref or step.ref
        if not await uow.set_checklist_step_completion(lane, checklist.version, name, ref):
            raise LedgerError("conflict", "the checklist step is no longer open for this version")
        if checklist.open_steps() == (step,):
            await propose_lane_archive(uow, lane)
            await uow.append(
                NewEvent(
                    "core",
                    CHECKLIST_EMPTY,
                    f"{lane}:{checklist.version}",
                    {"lane": lane, "version": checklist.version},
                    lane_id=lane,
                )
            )
        return {"changed": True, **asdict(replace(step, completion_ref=ref))}
    raise LedgerError("not_found", "checklist step not found")
