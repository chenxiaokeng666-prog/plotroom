"""The ``Store`` port: what core needs from a project's storage."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any, Protocol

from plotroom.core.actions import Action, QueuedAction
from plotroom.core.claims import Claim
from plotroom.core.events import Event
from plotroom.core.github import FetchCursor, FetchRetry, GitHubSummary, PullRequest
from plotroom.core.github_projection import GitHubResource
from plotroom.core.lanes import Lane
from plotroom.core.next_items import Item
from plotroom.core.pulls import PullListing
from plotroom.ports.work_items import WorkItem

if TYPE_CHECKING:
    from plotroom.core.ask_checks import Ask, IssueComment
    from plotroom.core.budgets import Budget
    from plotroom.core.checklists import Checklist, FollowUpStep, ReminderStep
    from plotroom.core.goal_projection import GoalFacts, StoredGoal
    from plotroom.core.human_queue import Decision
    from plotroom.core.lane_binding import SessionCheckout
    from plotroom.core.log_retention import KeptLog
    from plotroom.core.merge_gate import GateSnapshot
    from plotroom.core.outbox import OutboxLease, OutboxMessage, OutboxReadiness
    from plotroom.core.triggers import Trigger
    from plotroom.core.worker_ci import OwnedJobLog, PullCi

type Board = tuple[int, list[Item], dict[str, int], list[Lane]]


class Transaction(Protocol):
    """One open writer transaction (AD-14): all of it commits or rolls back together."""

    async def find_event(self, source: str, kind: str, upstream_id: str) -> Event | None:
        """The stored event with this identity, or ``None``."""
        ...

    async def latest_event(
        self,
        kind: str,
        *,
        fields: Mapping[str, str | bool] | None = None,
        after: int = 0,
    ) -> Event | None:
        """Find the latest event matching field values. Dots traverse nested objects."""
        ...

    async def latest_run_report(self, run_id: str) -> Event | None: ...

    async def lane_activity(self, lane: str) -> Event | None: ...

    async def insert_event(self, event: Event) -> None:
        """Store a new event whose ``seq`` came from ``allocate_seq`` in this transaction."""
        ...

    async def insert_decision(self, decision: Decision) -> None: ...

    async def find_claude_turn(self, session: str, aliases: tuple[str, ...]) -> Event | None: ...

    async def bind_claude_turn(
        self, session: str, aliases: tuple[str, ...], event: str
    ) -> None: ...

    async def allocate_seq(self) -> int:
        """The project's next integer ``seq`` (AD-9). Rolled back with the transaction."""
        ...

    async def find_noop_receipt(self, command: str, key: str) -> dict[str, Any] | None: ...

    async def ask_for_comment(self, repository: str, comment_id: int) -> Ask | None: ...

    async def find_ask(self, ask_id: str) -> Ask | None: ...

    async def save_ask(self, ask: Ask) -> None: ...

    async def save_goal(self, goal: StoredGoal) -> None: ...

    async def goals_use_blockers(self) -> bool: ...

    async def unsettled_asks(self, repository: str) -> list[Ask]: ...

    async def ask_comments(
        self, repository: str, issues: set[int]
    ) -> dict[int, list[IssueComment]]: ...

    async def ask_comment_histories(
        self, repository: str, issues: set[int]
    ) -> dict[int, tuple[str, frozenset[int]]]: ...

    async def insert_noop_receipt(
        self, command: str, key: str, receipt: dict[str, Any]
    ) -> None: ...

    async def active_item_subjects(self, kind: str) -> set[str]: ...

    async def active_items(self, kind: str) -> list[Item]: ...

    async def find_item(self, item_id: str) -> Item | None: ...
    async def active_item(self, key: str) -> Item | None: ...
    async def save_item(self, item: Item, *, record_change: bool = True) -> None: ...
    async def record_item_change(self, item: Item) -> None: ...

    async def insert_action(self, action: Action) -> None: ...

    async def update_action(self, action: Action) -> None: ...

    async def bridge_action(
        self, workers: tuple[str, ...], now: str, act_id: str | None
    ) -> Action | None: ...

    async def insert_outbox(self, message: OutboxMessage) -> None: ...

    async def lease_outbox(
        self, lease_id: str, now: str, expires_at: str
    ) -> OutboxLease | None: ...

    async def complete_outbox(self, lease_id: str, now: str) -> str | None: ...

    async def retire_stale_outbox(self, now: str) -> None: ...

    async def find_trigger(self, trigger_id: str) -> Trigger | None: ...

    async def open_triggers(self) -> list[Trigger]: ...

    async def save_trigger(self, trigger: Trigger) -> None: ...

    async def first_matching_pull(self, repository: str, pattern: str) -> int | None: ...

    async def find_lane(self, lane_id: str) -> Lane | None: ...

    async def find_budget(self, run: str) -> Budget | None: ...

    async def insert_budget(self, budget: Budget) -> None: ...

    async def reserve_openrouter_key(self, reservation: str, run: str) -> bool: ...

    async def update_budget_spend(self, budget: Budget) -> None: ...

    async def has_routes(self) -> bool: ...

    async def find_route(self, action_kind: str) -> str | None: ...

    async def save_route(self, action_kind: str, lane: str) -> None: ...

    async def worker_lanes(self, worker: str) -> list[Lane]:
        """The worker's open lanes, by id."""
        ...

    async def branch_lane(self, branch: str) -> Lane | None: ...

    async def branch_lanes(self, branch: str) -> list[Lane]: ...

    async def active_lanes(self) -> list[Lane]: ...

    async def save_lane(self, lane: Lane) -> None: ...

    async def find_checklist(self, lane: str) -> Checklist | None: ...

    async def save_checklist(self, checklist: Checklist) -> None: ...

    async def set_checklist_step_completion(
        self, lane: str, version: int, step: str, completion_ref: str
    ) -> bool:
        """Update an open step of the lane's active checklist at the given version."""
        ...

    async def follow_up_steps(self, lane: str) -> tuple[FollowUpStep, ...]: ...

    async def find_follow_up_step(self, lane: str, step_id: str) -> FollowUpStep | None: ...

    async def insert_follow_up_step(self, step: FollowUpStep) -> None: ...

    async def set_follow_up_completion(
        self, lane: str, step_id: str, completion_ref: str
    ) -> None: ...

    async def reminder_steps(self, cutoff: str) -> tuple[ReminderStep, ...]:
        """Open steps on live lanes merged or moved at or before the cutoff."""
        ...

    async def lane_claims(self, lane: str | None = None) -> list[Claim]: ...

    async def save_claims(self, claims: list[Claim]) -> None: ...

    async def delete_claims(self, lane: str, globs: list[str] | None) -> None: ...

    async def ready_work_items(self) -> tuple[WorkItem, ...]: ...

    async def replace_work_items(self, items: tuple[WorkItem, ...]) -> None: ...

    async def claimed_work_items(self) -> set[str]: ...

    async def work_item_holders(self) -> dict[str, list[str]]:
        """Each work item a lane that is not archived holds, and those lanes' ids in order."""
        ...

    async def pull_request(self, repository: str, number: int) -> PullRequest | None: ...

    async def open_branch_pull(self, repository: str, branch: str) -> PullRequest | None: ...

    async def latest_merge_verdict(self, repository: str, number: int) -> Event | None: ...

    async def save_merge_verdict(self, repository: str, number: int, seq: int) -> None: ...

    async def deploy_freeze(self) -> str | None: ...

    async def set_deploy_freeze(self, reason: str | None) -> None: ...

    async def open_pulls(self, repository: str) -> tuple[PullRequest, ...]: ...

    async def detail_capacity_exceeded(self, repository: str) -> bool: ...

    async def save_github_resource(
        self, repository: str, resource: str, scope: str, result: GitHubResource
    ) -> None: ...

    async def save_pull_request(self, pull: PullRequest) -> None: ...

    async def github_resource(
        self, repository: str, resource: str, scope: str = ""
    ) -> GitHubResource | None: ...

    async def pulls_at_heads(
        self, repository: str, heads: Collection[str]
    ) -> tuple[PullRequest, ...]:
        """The pull requests, of any state, whose head is one of ``heads``."""
        ...

    async def last_job_log(self, repository: str) -> str:
        """The scope that sorts last among the kept job logs, or empty when there is none."""
        ...

    async def kept_job_logs(
        self, repository: str, after: str, until: str, limit: int
    ) -> tuple[KeptLog, ...]:
        """The kept job logs with a scope after ``after`` and up to ``until``, in scope order,
        without their text."""
        ...

    async def mark_job_log(self, repository: str, scope: str, unreachable_since: str) -> None: ...

    async def delete_job_log(self, repository: str, scope: str) -> None: ...

    async def fetch_cursor(self, repository: str, resource: str) -> FetchCursor | None: ...

    async def save_fetch_cursor(
        self, repository: str, resource: str, cursor: FetchCursor
    ) -> None: ...

    async def save_fetch_retry(
        self, repository: str, resource: str, retry: FetchRetry | None
    ) -> None: ...


class Store(Protocol):
    async def github_pull_targets(self, repository: str) -> tuple[PullRequest, ...]: ...

    async def github_held_pull_targets(self, repository: str) -> tuple[PullRequest, ...]:
        """Merged PRs held only for an open JUnit read of their head, least recently read first."""
        ...

    async def github_unread_junit_heads(
        self, repository: str, targeted: Collection[str]
    ) -> tuple[str, ...]:
        """Heads whose stored checks have open JUnit lookups and that no pull request reads
        again: none at them is open or lacks the done stamp of its detail read, and they are not
        among the heads the poll ``targeted``. Heads a visit left waiting come first, then those
        never visited, then those visited longest ago.
        """
        ...

    async def github_pending_merge_shas(
        self, repository: str, as_of: str, limit: int
    ) -> tuple[PullRequest, ...]: ...

    """One project's ledger storage (AD-4: a store is opened for exactly one project)."""

    @property
    def project_id(self) -> str: ...

    async def revision(self) -> str | None:
        """The schema revision the project file is at, or ``None`` for an unmigrated file."""
        ...

    def transaction(self) -> AbstractAsyncContextManager[Transaction]:
        """Open the project's one writer transaction.

        Commits when the block exits normally and rolls back on any exception. Only the project
        writer calls this (AD-3); a second concurrent entry raises ``RuntimeError``.
        """
        ...

    async def head_seq(self) -> int:
        """The last allocated ``seq`` (0 when nothing has been written). Reads committed state."""
        ...

    async def events_after(self, seq: int, limit: int = 100) -> list[Event]:
        """Committed events above ``seq``, ascending, at most ``limit``; none when it is below 1."""
        ...

    async def read_board(self, role: str) -> Board: ...

    async def read_snapshot(
        self,
        role: str,
        repository: str | None,
        *,
        checklist_lane: str | None = None,
        include_github_health: bool = False,
        refusals_since: str | None = None,
    ) -> tuple[
        Board, GitHubSummary | None, dict[str, int], int, str | None, FetchCursor | None
    ]: ...

    async def read_claims(
        self, role: str, lane: str | None, offset: int, limit: int
    ) -> tuple[int, list[Claim]]: ...

    async def read_pulls(
        self, repository: str, state: str | None, offset: int, limit: int
    ) -> tuple[int, list[PullListing]]: ...

    async def read_brief_claims(self, worker: str) -> tuple[str | None, list[Claim]]:
        """Read all active claims and, when the worker holds exactly one, its lane, in one
        snapshot."""
        ...

    async def read_pull_ci(
        self,
        repository: str,
        worker: str | None,
        pr: int,
        ignored: Collection[str],
        *,
        checkout: SessionCheckout | None = None,
        shared: Collection[str] = (),
    ) -> PullCi | None:
        """The PR's checks at its head; None when it is missing or ``worker`` does not own it.

        ``checkout`` and ``shared`` scope a worker's session in the same snapshot; a scoped
        session is refused with ``LedgerError`` where an unscoped one gets None.
        """
        ...

    async def read_owned_job_log(
        self,
        repository: str,
        worker: str,
        job: int,
        ignored: Collection[str],
        *,
        checkout: SessionCheckout | None = None,
        shared: Collection[str] = (),
    ) -> OwnedJobLog:
        """The kept log of a failed job of a PR ``worker`` owns, in one snapshot, scoped as
        ``read_pull_ci`` is."""
        ...

    async def read_overlaps(
        self, role: str, lane: str | None, pr: int | None, offset: int, limit: int
    ) -> tuple[int, list[Item]]: ...

    async def list_triggers(self, lane: str | None) -> list[Trigger]: ...

    async def read_budgets(self, run: str | None) -> list[Budget]: ...

    async def read_merge_gate(self, repository: str | None, number: int) -> GateSnapshot: ...

    async def list_decisions(self, governs: str | None) -> list[Decision]: ...

    async def list_asks(self, stale_only: bool) -> list[Ask]: ...

    async def goals_use_blockers(self) -> bool: ...

    async def read_goals(
        self,
        name: str | None,
        repository: str | None,
        human_login: str | None,
    ) -> tuple[list[StoredGoal], GoalFacts | None]: ...

    async def pending_ask_issues(self, repository: str) -> set[int]: ...

    async def pull_request(self, repository: str, number: int) -> PullRequest | None: ...

    async def github_resource(
        self, repository: str, resource: str, scope: str = ""
    ) -> GitHubResource | None: ...

    async def fetch_cursor(self, repository: str, resource: str) -> FetchCursor | None: ...

    async def fetch_retry(self, repository: str, resource: str) -> FetchRetry | None: ...

    async def read_next(
        self, role: str, offset: int, limit: int, kind: str | None = None
    ) -> tuple[int, list[Item]]: ...

    async def read_open_item(self, role: str, item_id: str) -> Item | None: ...

    async def read_acknowledged(
        self, role: str, kind: str, since: str | None, before: str | None, offset: int, limit: int
    ) -> tuple[int, list[dict[str, Any]]]: ...

    async def first_item_change(
        self, role: str, cursor: int
    ) -> tuple[int, dict[str, Any] | None]: ...

    async def pending_action(self) -> Action | None: ...

    async def pending_actions(
        self,
        *,
        after: int,
        limit: int,
        skip_branch_updates: bool = False,
        skip_controller_merges: bool = False,
        skip_bridge_workers: tuple[str, ...] | None = None,
    ) -> tuple[QueuedAction, ...]: ...

    async def outbox_readiness(self, now: str) -> OutboxReadiness: ...

    async def bridge_readiness(self, workers: tuple[str, ...], now: str) -> OutboxReadiness: ...

    async def ready_work_items(self) -> tuple[WorkItem, ...]: ...

    async def close(self) -> None: ...
