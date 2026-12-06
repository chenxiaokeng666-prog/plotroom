"""The ledger's SQL: the writer transaction and the event reads (SQLAlchemy Core, no ORM)."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from plotroom.adapters.store_sqlite import (
    actions_sql,
    asks_sql,
    backfill_sql,
    budgets_sql,
    checklists_sql,
    claims_sql,
    embedding_sql,
    github_sql,
    goals_sql,
    human_queue_sql,
    items_sql,
    lanes_sql,
    outbox_sql,
    routes_sql,
    search_sql,
    triggers_sql,
    work_items_sql,
)
from plotroom.core.actions import Action
from plotroom.core.ask_checks import Ask, IssueComment
from plotroom.core.claims import Claim
from plotroom.core.events import Event
from plotroom.core.github import FetchCursor, FetchRetry, PullRequest
from plotroom.core.github_projection import GitHubResource
from plotroom.core.goal_projection import StoredGoal
from plotroom.core.lanes import Lane
from plotroom.core.log_retention import KeptLog
from plotroom.core.next_items import Item
from plotroom.core.search_sources import event_record
from plotroom.ports.search import (
    BackfillPage,
    BackfillPosition,
    BackfillSource,
    EmbeddingModel,
    IndexedEmbedding,
    SearchRecord,
)
from plotroom.ports.work_items import WorkItem

if TYPE_CHECKING:
    from plotroom.core.budgets import Budget
    from plotroom.core.checklists import Checklist, FollowUpStep, ReminderStep
    from plotroom.core.human_queue import Decision
    from plotroom.core.outbox import OutboxLease, OutboxMessage
    from plotroom.core.triggers import Trigger

FIND_EVENT = text(
    "SELECT seq, id, source, kind, upstream_id, lane_id, fields, body, observed_at "
    "FROM events WHERE source = :source AND kind = :kind AND upstream_id = :uid"
)
FIND_INDEX_EVENT = text("SELECT * FROM events WHERE seq = :seq AND id = :id AND kind = :kind")
LATEST_EVENT = text("""
    SELECT events.* FROM events
    WHERE kind = :kind AND seq > :after
      AND NOT EXISTS (
        SELECT 1 FROM json_each(:fields) AS expected
        WHERE json_extract(events.fields, '$.' || expected.key) IS NOT expected.value
      )
    ORDER BY seq DESC LIMIT 1
""")
LATEST_RUN_REPORT = text("""
    SELECT * FROM events
    WHERE kind = 'run.status' AND json_extract(fields, '$.run_id') = :run_id
    ORDER BY seq DESC LIMIT 1
""")
LANE_ACTIVITY = text("""
    WITH scoped AS (
        SELECT * FROM events
        WHERE lane_id = :lane AND kind NOT IN ('core.trigger_fired', 'core.lane_marked')
        ORDER BY seq DESC LIMIT 1
    ), receipts AS (
        SELECT * FROM events
        WHERE kind IN ('core.lane_start', 'core.lane_update', 'core.lane_ready',
                       'core.lane_archive', 'core.claim', 'core.release')
          AND json_extract(fields, '$.args.lane') = :lane
        ORDER BY seq DESC LIMIT 1
    )
    SELECT * FROM scoped UNION ALL SELECT * FROM receipts ORDER BY seq DESC LIMIT 1
""")
INSERT_EVENT = text(
    "INSERT INTO events (seq, id, source, kind, upstream_id, lane_id, fields, body, observed_at) "
    "VALUES (:seq, :id, :source, :kind, :uid, :lane_id, :fields, :body, :observed_at)"
)
FIND_CLAUDE_TURN = text("""
    SELECT events.* FROM claude_turn_aliases AS matched JOIN events ON events.id = matched.event_id
    WHERE matched.session = :session AND matched.alias = :alias
      AND (:index_alias IS NULL OR NOT EXISTS (
        SELECT 1 FROM claude_turn_aliases AS indexed
        WHERE indexed.event_id = matched.event_id AND indexed.session = matched.session
          AND indexed.alias GLOB 'index:*' AND indexed.alias != :index_alias
      ))
    ORDER BY events.seq DESC LIMIT 1
""")
BIND_CLAUDE_TURN = text(
    "INSERT INTO claude_turn_aliases (session, alias, event_id) VALUES (:session, :alias, :event) "
    "ON CONFLICT DO NOTHING"
)
FIND_NOOP_RECEIPT = text(
    "SELECT receipt FROM noop_command_receipts WHERE command = :command AND request_key = :key"
)
INSERT_NOOP_RECEIPT = text(
    "INSERT INTO noop_command_receipts (command, request_key, receipt) "
    "VALUES (:command, :key, :receipt)"
)
ALLOCATE_SEQ = text("UPDATE project_seq SET value = value + 1 WHERE id = 1 RETURNING value")
HEAD_SEQ = text("SELECT value FROM project_seq WHERE id = 1")
EVENTS_AFTER = text(
    "SELECT seq, id, source, kind, upstream_id, lane_id, fields, body, observed_at "
    "FROM events WHERE seq > :seq ORDER BY seq LIMIT max(:limit, 0)"
)
LATEST_MERGE_VERDICT = text("""
    SELECT events.* FROM merge_verdicts JOIN events ON events.seq = merge_verdicts.event_seq
    WHERE merge_verdicts.repository = :repository AND merge_verdicts.number = :number
""")
SAVE_MERGE_VERDICT = text("""
    INSERT INTO merge_verdicts (repository, number, event_seq) VALUES (:repository, :number, :seq)
    ON CONFLICT (repository, number) DO UPDATE SET event_seq = excluded.event_seq
""")
DEPLOY_FREEZE = text("SELECT value FROM project_meta WHERE key = 'merge.deploy_freeze'")
SAVE_DEPLOY_FREEZE = text("""
    INSERT INTO project_meta (key, value) VALUES ('merge.deploy_freeze', :reason)
    ON CONFLICT (key) DO UPDATE SET value = excluded.value
""")
CLEAR_DEPLOY_FREEZE = text("DELETE FROM project_meta WHERE key = 'merge.deploy_freeze'")


def event_from_row(row: Row[Any]) -> Event:
    return Event(
        seq=row.seq,
        id=row.id,
        source=row.source,
        kind=row.kind,
        upstream_id=row.upstream_id,
        lane_id=row.lane_id,
        fields=json.loads(row.fields),
        body=row.body,
        observed_at=row.observed_at,
    )


class SqliteTransaction:
    """Implements ``plotroom.ports.Transaction`` on the writer connection's open transaction."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection
        self._expired = False
        self._branch_candidates: dict[str, tuple[tuple[int, str], ...]] = {}

    def expire(self) -> None:
        """End the handle's life with its transaction: the connection serves the next input."""
        self._expired = True

    def _live(self) -> AsyncConnection:
        if self._expired:
            raise RuntimeError("this transaction has ended; a retained handle cannot write")
        return self._connection

    async def find_event(self, source: str, kind: str, upstream_id: str) -> Event | None:
        result = await self._live().execute(
            FIND_EVENT, {"source": source, "kind": kind, "uid": upstream_id}
        )
        row = result.first()
        return None if row is None else event_from_row(row)

    async def latest_merge_verdict(self, repository: str, number: int) -> Event | None:
        row = (
            await self._live().execute(
                LATEST_MERGE_VERDICT, {"repository": repository, "number": number}
            )
        ).first()
        return None if row is None else event_from_row(row)

    async def save_merge_verdict(self, repository: str, number: int, seq: int) -> None:
        await self._live().execute(
            SAVE_MERGE_VERDICT, {"repository": repository, "number": number, "seq": seq}
        )

    async def latest_event(
        self,
        kind: str,
        *,
        fields: Mapping[str, str | bool] | None = None,
        after: int = 0,
    ) -> Event | None:
        result = await self._live().execute(
            LATEST_EVENT,
            {"kind": kind, "after": after, "fields": json.dumps(fields or {})},
        )
        row = result.first()
        return None if row is None else event_from_row(row)

    async def latest_run_report(self, run_id: str) -> Event | None:
        row = (await self._live().execute(LATEST_RUN_REPORT, {"run_id": run_id})).first()
        return None if row is None else event_from_row(row)

    async def lane_activity(self, lane: str) -> Event | None:
        row = (await self._live().execute(LANE_ACTIVITY, {"lane": lane})).first()
        return None if row is None else event_from_row(row)

    async def deploy_freeze(self) -> str | None:
        return (await self._live().execute(DEPLOY_FREEZE)).scalar_one_or_none()

    async def set_deploy_freeze(self, reason: str | None) -> None:
        connection = self._live()
        if reason is None:
            await connection.execute(CLEAR_DEPLOY_FREEZE)
        else:
            await connection.execute(SAVE_DEPLOY_FREEZE, {"reason": reason})

    async def insert_event(self, event: Event) -> None:
        await self._live().execute(
            INSERT_EVENT,
            {
                "seq": event.seq,
                "id": event.id,
                "source": event.source,
                "kind": event.kind,
                "uid": event.upstream_id,
                "lane_id": event.lane_id,
                "fields": json.dumps(event.fields, separators=(",", ":"), allow_nan=False),
                "body": event.body,
                "observed_at": event.observed_at,
            },
        )

    async def index_event(self, engine: AsyncEngine, event: Event) -> None:
        connection = self._live()
        if connection.engine is not engine:
            raise RuntimeError("cannot index an event through another project's transaction")
        row = (
            await connection.execute(
                FIND_INDEX_EVENT, {"seq": event.seq, "id": event.id, "kind": event.kind}
            )
        ).first()
        if row is None:
            raise RuntimeError("cannot index an event without its matching local event")
        await search_sql.index_record(
            connection, event_record(event_from_row(row)), only_if_absent=True
        )

    async def index_record(
        self, engine: AsyncEngine, record: SearchRecord, *, only_if_absent: bool
    ) -> None:
        connection = self._live()
        if connection.engine is not engine:
            raise RuntimeError("cannot index a record through another project's transaction")
        await search_sql.index_record(connection, record, only_if_absent=only_if_absent)

    async def commit_search_backfill(
        self,
        engine: AsyncEngine,
        source: BackfillSource,
        expected: BackfillPosition,
        page: BackfillPage,
    ) -> bool:
        connection = self._live()
        if connection.engine is not engine:
            raise RuntimeError("cannot backfill search through another project's transaction")
        return await backfill_sql.commit(connection, source, expected, page)

    async def commit_embedding_batch(
        self,
        engine: AsyncEngine,
        model: EmbeddingModel,
        expected: int,
        through: int,
        records: tuple[IndexedEmbedding, ...],
    ) -> bool:
        connection = self._live()
        if connection.engine is not engine:
            raise RuntimeError("cannot index vectors through another project's transaction")
        return await embedding_sql.commit_batch(connection, model, expected, through, records)

    async def find_claude_turn(self, session: str, aliases: tuple[str, ...]) -> Event | None:
        index = next((alias for alias in aliases if alias.startswith("index:")), None)
        for alias in aliases:
            result = await self._live().execute(
                FIND_CLAUDE_TURN, {"session": session, "alias": alias, "index_alias": index}
            )
            if (row := result.first()) is not None:
                return event_from_row(row)
        return None

    async def bind_claude_turn(self, session: str, aliases: tuple[str, ...], event: str) -> None:
        await self._live().execute(
            BIND_CLAUDE_TURN,
            [{"session": session, "alias": alias, "event": event} for alias in aliases],
        )

    async def allocate_seq(self) -> int:
        result = await self._live().execute(ALLOCATE_SEQ)
        return int(result.scalar_one())

    async def find_noop_receipt(self, command: str, key: str) -> dict[str, Any] | None:
        value = (
            await self._live().execute(FIND_NOOP_RECEIPT, {"command": command, "key": key})
        ).scalar_one_or_none()
        receipt: dict[str, Any] | None = None if value is None else json.loads(value)
        return receipt

    async def insert_noop_receipt(self, command: str, key: str, receipt: dict[str, Any]) -> None:
        await self._live().execute(
            INSERT_NOOP_RECEIPT, {"command": command, "key": key, "receipt": json.dumps(receipt)}
        )

    async def active_item_subjects(self, kind: str) -> set[str]:
        return await items_sql.active_item_subjects(self._live(), kind)

    async def active_items(self, kind: str) -> list[Item]:
        return await items_sql.active_items(self._live(), kind)

    async def find_item(self, item_id: str) -> Item | None:
        return await items_sql.find_item(self._live(), item_id)

    async def active_item(self, key: str) -> Item | None:
        return await items_sql.active_item(self._live(), key)

    async def ready_work_items(self) -> tuple[WorkItem, ...]:
        return await work_items_sql.ready_work_items(self._live())

    async def replace_work_items(self, items: tuple[WorkItem, ...]) -> None:
        await work_items_sql.replace_work_items(self._live(), items)

    async def claimed_work_items(self) -> set[str]:
        return await work_items_sql.claimed_work_items(self._live())

    async def work_item_holders(self) -> dict[str, list[str]]:
        return await work_items_sql.work_item_holders(self._live())

    async def find_lane(self, lane_id: str) -> Lane | None:
        return await lanes_sql.find_lane(self._live(), lane_id)

    async def find_budget(self, run: str) -> Budget | None:
        return await budgets_sql.find_budget(self._live(), run)

    async def insert_budget(self, budget: Budget) -> None:
        await budgets_sql.insert_budget(self._live(), budget)

    async def reserve_openrouter_key(self, reservation: str, run: str) -> bool:
        return await budgets_sql.reserve_openrouter_key(self._live(), reservation, run)

    async def update_budget_spend(self, budget: Budget) -> None:
        await budgets_sql.update_budget_spend(self._live(), budget)

    async def has_routes(self) -> bool:
        return await routes_sql.has_routes(self._live())

    async def find_route(self, action_kind: str) -> str | None:
        return await routes_sql.find_route(self._live(), action_kind)

    async def save_route(self, action_kind: str, lane: str) -> None:
        await routes_sql.save_route(self._live(), action_kind, lane)

    async def worker_lanes(self, worker: str) -> list[Lane]:
        return await lanes_sql.worker_lanes(self._live(), worker)

    async def branch_lane(self, branch: str) -> Lane | None:
        return await lanes_sql.branch_lane(self._live(), branch)

    async def branch_lanes(self, branch: str) -> list[Lane]:
        return await lanes_sql.branch_lanes(self._live(), branch)

    async def active_lanes(self) -> list[Lane]:
        return await lanes_sql.board_lanes(self._live(), "orchestrator")

    async def lane_claims(self, lane: str | None = None) -> list[Claim]:
        return await claims_sql.read_claims(self._live(), "orchestrator", lane)

    async def save_claims(self, claims: list[Claim]) -> None:
        await claims_sql.save_claims(self._live(), claims)

    async def delete_claims(self, lane: str, globs: list[str] | None) -> None:
        await claims_sql.delete_claims(self._live(), lane, globs)

    async def pull_request(self, repository: str, number: int) -> PullRequest | None:
        return await github_sql.pull_request(self._live(), repository, number)

    async def open_branch_pull(self, repository: str, branch: str) -> PullRequest | None:
        return await github_sql.open_branch_pull(self._live(), repository, branch)

    async def open_pulls(self, repository: str) -> tuple[PullRequest, ...]:
        return await github_sql.open_pulls(self._live(), repository)

    async def detail_capacity_exceeded(self, repository: str) -> bool:
        return await github_sql.detail_capacity_exceeded(self._live(), repository)

    async def save_pull_request(self, pull: PullRequest) -> None:
        await github_sql.save_pull_request(self._live(), pull)
        self._branch_candidates.pop(pull.repository, None)

    async def github_resource(
        self, repository: str, resource: str, scope: str = ""
    ) -> GitHubResource | None:
        return await github_sql.github_resource(self._live(), repository, resource, scope)

    async def save_github_resource(
        self, repository: str, resource: str, scope: str, result: GitHubResource
    ) -> None:
        await github_sql.save_github_resource(self._live(), repository, resource, scope, result)

    async def pulls_at_heads(
        self, repository: str, heads: Collection[str]
    ) -> tuple[PullRequest, ...]:
        return await github_sql.pulls_at_heads(self._live(), repository, heads)

    async def last_job_log(self, repository: str) -> str:
        return await github_sql.last_job_log(self._live(), repository)

    async def kept_job_logs(
        self, repository: str, after: str, until: str, limit: int
    ) -> tuple[KeptLog, ...]:
        return await github_sql.kept_job_logs(self._live(), repository, after, until, limit)

    async def mark_job_log(self, repository: str, scope: str, unreachable_since: str) -> None:
        await github_sql.mark_job_log(self._live(), repository, scope, unreachable_since)

    async def delete_job_log(self, repository: str, scope: str) -> None:
        await github_sql.delete_job_log(self._live(), repository, scope)

    async def fetch_cursor(self, repository: str, resource: str) -> FetchCursor | None:
        return await github_sql.fetch_cursor(self._live(), repository, resource)

    async def save_fetch_cursor(self, repository: str, resource: str, cursor: FetchCursor) -> None:
        await github_sql.save_fetch_cursor(self._live(), repository, resource, cursor)

    async def save_fetch_retry(
        self, repository: str, resource: str, retry: FetchRetry | None
    ) -> None:
        await github_sql.save_fetch_retry(self._live(), repository, resource, retry)

    async def save_lane(self, lane: Lane) -> None:
        await lanes_sql.save_lane(self._live(), lane)

    async def find_checklist(self, lane: str) -> Checklist | None:
        return await checklists_sql.find_checklist(self._live(), lane)

    async def save_checklist(self, checklist: Checklist) -> None:
        await checklists_sql.save_checklist(self._live(), checklist)

    async def set_checklist_step_completion(
        self, lane: str, version: int, step: str, completion_ref: str
    ) -> bool:
        return await checklists_sql.set_checklist_step_completion(
            self._live(), lane, version, step, completion_ref
        )

    async def follow_up_steps(self, lane: str) -> tuple[FollowUpStep, ...]:
        return await checklists_sql.follow_up_steps(self._live(), lane)

    async def find_follow_up_step(self, lane: str, step_id: str) -> FollowUpStep | None:
        return await checklists_sql.find_follow_up_step(self._live(), lane, step_id)

    async def insert_follow_up_step(self, step: FollowUpStep) -> None:
        await checklists_sql.insert_follow_up_step(self._live(), step)

    async def set_follow_up_completion(self, lane: str, step_id: str, completion_ref: str) -> None:
        await checklists_sql.set_follow_up_completion(self._live(), lane, step_id, completion_ref)

    async def reminder_steps(self, cutoff: str) -> tuple[ReminderStep, ...]:
        return await checklists_sql.reminder_steps(self._live(), cutoff)

    async def insert_action(self, action: Action) -> None:
        await actions_sql.insert_action(self._live(), action)

    async def bridge_action(
        self, workers: tuple[str, ...], now: str, act_id: str | None
    ) -> Action | None:
        return await actions_sql.bridge_action(self._live(), workers, now, act_id)

    async def update_action(self, action: Action) -> None:
        await actions_sql.update_action(self._live(), action)

    async def insert_outbox(self, message: OutboxMessage) -> None:
        await outbox_sql.insert_outbox(self._live(), message)

    async def lease_outbox(self, lease_id: str, now: str, expires_at: str) -> OutboxLease | None:
        return await outbox_sql.lease_outbox(self._live(), lease_id, now, expires_at)

    async def complete_outbox(self, lease_id: str, now: str) -> str | None:
        return await outbox_sql.complete_outbox(self._live(), lease_id, now)

    async def retire_stale_outbox(self, now: str) -> None:
        await outbox_sql.retire_stale_outbox(self._live(), now)

    async def find_trigger(self, trigger_id: str) -> Trigger | None:
        return await triggers_sql.find_trigger(self._live(), trigger_id)

    async def insert_decision(self, decision: Decision) -> None:
        await human_queue_sql.insert_decision(self._live(), decision)

    async def ask_for_comment(self, repository: str, comment_id: int) -> Ask | None:
        return await asks_sql.ask_for_comment(self._live(), repository, comment_id)

    async def find_ask(self, ask_id: str) -> Ask | None:
        return await asks_sql.find_ask(self._live(), ask_id)

    async def goals_use_blockers(self) -> bool:
        return await goals_sql.goals_use_blockers(self._live())

    async def save_goal(self, goal: StoredGoal) -> None:
        await goals_sql.save_goal(self._live(), goal)

    async def save_ask(self, ask: Ask) -> None:
        await asks_sql.save_ask(self._live(), ask)

    async def unsettled_asks(self, repository: str) -> list[Ask]:
        return await asks_sql.unsettled_asks(self._live(), repository)

    async def ask_comment_histories(
        self, repository: str, issues: set[int]
    ) -> dict[int, tuple[str, frozenset[int]]]:
        return await asks_sql.ask_comment_histories(self._live(), repository, issues)

    async def ask_comments(
        self, repository: str, issues: set[int]
    ) -> dict[int, list[IssueComment]]:
        return await asks_sql.ask_comments(self._live(), repository, issues)

    async def open_triggers(self) -> list[Trigger]:
        return await triggers_sql.open_triggers(self._live())

    async def save_trigger(self, trigger: Trigger) -> None:
        await triggers_sql.save_trigger(self._live(), trigger)

    async def first_matching_pull(self, repository: str, pattern: str) -> int | None:
        connection = self._live()
        candidates = self._branch_candidates.get(repository)
        if candidates is None:
            candidates = await triggers_sql.branch_candidates(connection, repository)
            self._branch_candidates[repository] = candidates
        return next((number for number, branch in candidates if fnmatchcase(branch, pattern)), None)

    async def save_item(self, item: Item, *, record_change: bool = True) -> None:
        await items_sql.save_item(self._live(), item, record_change=record_change)

    async def record_item_change(self, item: Item) -> None:
        await items_sql.record_item_change(self._live(), item)
