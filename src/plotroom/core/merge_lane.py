"""Branch identity for the merge controller's one-open-PR rule."""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from plotroom.core.github import PullRequest
    from plotroom.core.lanes import Lane
    from plotroom.core.unit_of_work import UnitOfWork
    from plotroom.ports.store import Transaction


def branch_belongs_to(lane: Lane, branch: str) -> bool:
    """The branch rule alone: the lane's branch, or its pattern when it has one."""
    if lane.branch_pattern is None:
        return branch == lane.branch
    return fnmatchcase(branch, lane.branch_pattern)


def lane_matches_branch(lane: Lane, branch: str) -> bool:
    """Apply the merge gate branch rule to a current lane."""
    return lane.state != "archived" and branch_belongs_to(lane, branch)


def owning_lane(pull: PullRequest, lanes: Sequence[Lane]) -> Lane | None:
    """The lane that owns a pull request, by the gate's branch rule and else the number it named.

    Current lanes are tried first, so a pattern lane owns its PRs. When several lanes match the
    branch, the one that named this PR ready wins. After merge a lane no longer holds the number,
    so the branch rule is the one that holds. An archived lane owns a PR only when no current
    lane does and exactly one archived lane fits.
    """
    same_repository = pull.head_repository == pull.repository and bool(pull.branch)
    current = [lane for lane in lanes if lane.state != "archived"]
    if same_repository:
        matches = [lane for lane in current if lane_matches_branch(lane, pull.branch)]
        if len(matches) == 1:
            return matches[0]
        for lane in matches:
            if lane.pr == pull.number:
                return lane
        if matches:
            return None
    named = [lane for lane in current if lane.pr == pull.number]
    if len(named) == 1:
        return named[0]
    archived = [
        lane
        for lane in lanes
        if lane.state == "archived"
        and (lane.pr == pull.number or (same_repository and branch_belongs_to(lane, pull.branch)))
    ]
    return archived[0] if len(archived) == 1 else None


class MergeLaneIndex:
    """Bind branch patterns and first PRs once for one consistent repository view."""

    def __init__(self, lanes: list[Lane], pulls: tuple[PullRequest, ...]) -> None:
        self._lanes = lanes
        self._matches: dict[str, tuple[Lane, ...]] = {}
        self._first: dict[str, int] = {}
        for pull in pulls if lanes else ():
            if pull.head_repository != pull.repository or not pull.branch:
                continue
            for lane in self._matching(pull.branch):
                first = self._first.get(lane.id)
                if first is None or pull.number < first:
                    self._first[lane.id] = pull.number

    def _matching(self, branch: str) -> tuple[Lane, ...]:
        if branch not in self._matches:
            self._matches[branch] = tuple(
                lane for lane in self._lanes if lane_matches_branch(lane, branch)
            )
        return self._matches[branch]

    def evidence(self, pull: PullRequest | None) -> tuple[Lane | None, int | None, bool]:
        if pull is None or pull.head_repository != pull.repository or not pull.branch:
            return None, None, False
        matches = self._matching(pull.branch)
        if len(matches) != 1:
            return None, None, bool(matches)
        lane = matches[0]
        first = self._first.get(lane.id)
        earlier = (
            first if pull.state == "open" and first is not None and first < pull.number else None
        )
        return lane, earlier, False


async def merge_lane_evidence(
    reader: Transaction | UnitOfWork, pull: PullRequest | None
) -> tuple[Lane | None, int | None, bool]:
    """Resolve the same evidence for one ad hoc gate read."""
    if pull is None or pull.head_repository != pull.repository or not pull.branch:
        return None, None, False
    lanes = await reader.active_lanes()
    if not lanes:
        return None, None, False
    index = MergeLaneIndex(lanes, await reader.open_pulls(pull.repository))
    return index.evidence(pull)
