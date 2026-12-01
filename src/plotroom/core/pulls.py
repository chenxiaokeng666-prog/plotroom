"""The project's pull requests as one listing: the projection joined to labels, lane and verdict."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plotroom.core.github import PullRequest

PULL_STATES = ("open", "closed", "merged")
# Who may read the listing: the roles that decide and run merges.
PULL_READERS = frozenset({"orchestrator", "clerk"})


@dataclass(frozen=True)
class PullListing:
    """One pull request row with what the listing adds to it."""

    pull: PullRequest
    lane: str | None
    labels: tuple[str, ...] | None  # None until the labels have been read
    verdict: str | None  # the latest merge-gate verdict for the current head, if any
    refusals: tuple[str, ...] = ()

    @property
    def merge_state(self) -> str:
        """merged, closed, or for an open PR the gate's MERGE or REFUSE (else unevaluated)."""
        if self.pull.state != "open":
            return self.pull.state
        return self.verdict or "unevaluated"

    def render(self) -> dict[str, Any]:
        pull = self.pull
        row: dict[str, Any] = {
            "number": pull.number,
            "title": pull.title,
            "head_sha": pull.head_sha,
            "branch": pull.branch,
            "state": pull.state,
            "draft": pull.draft,
            "merge_state": self.merge_state,
            "labels": None if self.labels is None else list(self.labels),
            "merged_at": pull.merged_at,
            "merge_commit": pull.merge_commit_sha,
            "merged_by": pull.merged_by,
            "auto_merge": {
                "armed": pull.auto_merge_armed,
                "by": pull.auto_merge_by,
                "at": pull.auto_merge_at,
            },
            "lane": self.lane,
            "as_of": pull.as_of,
        }
        if self.refusals:
            row["refusals"] = list(self.refusals)
        return row

    def minimal(self) -> dict[str, Any]:
        return {"number": self.pull.number, "state": self.pull.state}
