"""Persistence for the project GitHub projection."""

import json
from collections.abc import Collection
from dataclasses import asdict, replace
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from plotroom.adapters.store_sqlite.lanes_sql import lanes_for_pulls
from plotroom.core.github import (
    ACTIVE_PULL_DETAIL_BUDGET,
    HELD_JUNIT_PULL_BUDGET,
    JUNIT_RELEASED,
    JUNIT_WAIT,
    JUNIT_WAIT_ENDED,
    MERGE_SHA_ATTEMPT_PREFIX,
    MERGE_SHA_EXHAUSTED,
    PULL_BACKFILL,
    PULL_DETAIL_ATTEMPT_PREFIX,
    PULL_REQUESTS,
    TERMINAL_PULL_DETAIL_BUDGET,
    UNREAD_HEAD_NEXT,
    UNREAD_HEAD_PREFIX,
    UNREAD_JUNIT_HEAD_BUDGET,
    FetchCursor,
    FetchRetry,
    GitHubSummary,
    PullBackfill,
    PullRequest,
)
from plotroom.core.github_projection import (
    LABELS,
    MAIN,
    MAIN_CI,
    GitHubRecord,
    GitHubResource,
    main_failure_reason,
    recorded_failure,
    refusal_reason,
    standing_failure_since,
)
from plotroom.core.lanes import Lane, with_projected_pr
from plotroom.core.log_retention import KeptLog
from plotroom.core.main_red import JOB_LOGS
from plotroom.core.merge_lane import owning_lane
from plotroom.core.pulls import PullListing

PULL = text(
    "SELECT * FROM github_pull_requests WHERE repository = :repository AND number = :number"
)
SAVE_PULL = text("""
    INSERT INTO github_pull_requests
      (repository, number, branch, head_sha, head_repository, state, updated_at,
       as_of, complete, version, draft, merge_commit_sha, merged_at, merged_by,
       auto_merge_armed, auto_merge_by, auto_merge_at, title)
    VALUES (
      :repository, :number, :branch, :head_sha, :head_repository, :state, :updated_at,
      :as_of, :complete, :version, :draft, :merge_commit_sha, :merged_at, :merged_by,
      :auto_merge_armed, :auto_merge_by, :auto_merge_at, :title
    )
    ON CONFLICT (repository, number) DO UPDATE SET branch = excluded.branch,
      head_sha = excluded.head_sha, state = excluded.state, updated_at = excluded.updated_at,
      head_repository = excluded.head_repository,
      as_of = excluded.as_of, complete = excluded.complete, version = excluded.version,
      draft = excluded.draft, merge_commit_sha = excluded.merge_commit_sha,
      merged_at = excluded.merged_at, merged_by = excluded.merged_by,
      auto_merge_armed = excluded.auto_merge_armed, auto_merge_by = excluded.auto_merge_by,
      auto_merge_at = excluded.auto_merge_at, title = excluded.title
""")
CURSOR = text("""
    SELECT watermark, as_of, generation FROM github_fetch_cursors
    WHERE repository = :repository AND resource = :resource
""")
SAVE_CURSOR = text("""
    INSERT INTO github_fetch_cursors (repository, resource, watermark, as_of, generation)
    VALUES (:repository, :resource, :watermark, :as_of, :generation)
    ON CONFLICT (repository, resource) DO UPDATE SET watermark = excluded.watermark,
      as_of = excluded.as_of, generation = excluded.generation
""")
OPEN_COUNT = text("""
    SELECT count(*) FROM github_pull_requests WHERE repository = :repository AND state = 'open'
""")
BRANCH_HEAD = text("""
    SELECT * FROM github_pull_requests
    WHERE repository = :repository AND head_repository = :repository AND branch = :branch
      AND state = 'open' AND complete
    LIMIT 2
""")
BRANCH_HEADS = text("""
    SELECT pr.branch, MIN(pr.number) AS number, MIN(pr.head_sha) AS head_sha
    FROM github_pull_requests AS pr
    JOIN json_each(:branches) AS requested ON pr.branch = requested.value
    WHERE pr.repository = :repository AND pr.head_repository = :repository
      AND pr.state = 'open' AND pr.complete
    GROUP BY pr.branch HAVING COUNT(*) = 1
""")
PENDING_CHECKLIST_HEADS = text("""
    SELECT checklist.lane, checklist.pr, checklist.head_sha
    FROM json_each(:ready_lanes) AS requested
    JOIN lane_checklists AS checklist ON checklist.lane = requested.value
    JOIN github_pull_requests AS pr
      ON pr.repository = checklist.repository AND pr.number = checklist.pr
     AND pr.head_repository = checklist.repository AND pr.branch = checklist.branch
     AND pr.head_sha = checklist.head_sha
    WHERE checklist.repository = :repository AND checklist.state = 'pending'
      AND pr.state = 'open' AND pr.complete
""")
MERGED_CHECKLISTS = text("""
    SELECT checklist.lane, checklist.pr FROM json_each(:lanes) AS requested
    JOIN lane_checklists AS checklist ON checklist.lane = requested.value
    WHERE checklist.repository = :repository AND checklist.state = 'active'
""")
RETRY = text("""
    SELECT until, next_backoff FROM github_fetch_retries
    WHERE repository = :repository AND resource = :resource
""")
SAVE_RETRY = text("""
    INSERT INTO github_fetch_retries (repository, resource, until, next_backoff)
    VALUES (:repository, :resource, :until, :next_backoff)
    ON CONFLICT (repository, resource) DO UPDATE SET until = excluded.until,
      next_backoff = excluded.next_backoff
""")
CLEAR_RETRY = text("""
    DELETE FROM github_fetch_retries WHERE repository = :repository AND resource = :resource
""")


async def pull_request(
    connection: AsyncConnection, repository: str, number: int
) -> PullRequest | None:
    row = (await connection.execute(PULL, {"repository": repository, "number": number})).first()
    if row is None:
        return None
    return pull_from_row(row)


def pull_from_row(row: Row[Any]) -> PullRequest:
    return PullRequest(
        row.repository,
        row.number,
        row.branch,
        row.head_sha,
        row.head_repository,
        row.state,
        row.updated_at,
        row.as_of,
        bool(row.complete),
        row.version,
        None if row.draft is None else bool(row.draft),
        row.merge_commit_sha,
        row.merged_at,
        row.merged_by,
        None if row.auto_merge_armed is None else bool(row.auto_merge_armed),
        row.auto_merge_by,
        row.auto_merge_at,
        row.title,
    )


async def open_branch_pull(
    connection: AsyncConnection, repository: str, branch: str
) -> PullRequest | None:
    rows = (
        await connection.execute(BRANCH_HEAD, {"repository": repository, "branch": branch})
    ).all()
    return pull_from_row(rows[0]) if len(rows) == 1 else None


async def project_lane_heads(
    connection: AsyncConnection, repository: str, lanes: list[Lane]
) -> list[Lane]:
    if not lanes:
        return []
    branches = json.dumps(sorted({lane.branch for lane in lanes}))
    rows = await connection.execute(BRANCH_HEADS, {"repository": repository, "branches": branches})
    matches: dict[str, tuple[int | None, str | None]] = {
        row.branch: (row.number, row.head_sha) for row in rows
    }
    pending: dict[str, tuple[int, str]] = {}
    ready_lanes = [lane.id for lane in lanes if lane.state == "ready"]
    if ready_lanes:
        headers = await connection.execute(
            PENDING_CHECKLIST_HEADS,
            {"repository": repository, "ready_lanes": json.dumps(ready_lanes)},
        )
        pending = {row.lane: (row.pr, row.head_sha) for row in headers}
    # A checklist turns active when its PR merges, which leaves the lane no open PR to show.
    ids = json.dumps([lane.id for lane in lanes])
    rows = await connection.execute(MERGED_CHECKLISTS, {"repository": repository, "lanes": ids})
    merged: dict[str, int] = {row.lane: row.pr for row in rows}
    return [
        replace(
            with_projected_pr(lane, *pending.get(lane.id, matches.get(lane.branch, (None, None)))),
            merged_pr=merged.get(lane.id),
        )
        for lane in lanes
    ]


async def save_pull_request(connection: AsyncConnection, pull: PullRequest) -> None:
    await connection.execute(SAVE_PULL, asdict(pull))


async def fetch_cursor(
    connection: AsyncConnection, repository: str, resource: str
) -> FetchCursor | None:
    row = (
        await connection.execute(CURSOR, {"repository": repository, "resource": resource})
    ).first()
    return FetchCursor(row.watermark, row.as_of, row.generation) if row is not None else None


async def save_fetch_cursor(
    connection: AsyncConnection, repository: str, resource: str, cursor: FetchCursor
) -> None:
    await connection.execute(
        SAVE_CURSOR, {"repository": repository, "resource": resource, **asdict(cursor)}
    )


async def fetch_retry(
    connection: AsyncConnection, repository: str, resource: str
) -> FetchRetry | None:
    row = (
        await connection.execute(RETRY, {"repository": repository, "resource": resource})
    ).first()
    return FetchRetry(row.until, row.next_backoff) if row is not None else None


async def save_fetch_retry(
    connection: AsyncConnection, repository: str, resource: str, retry: FetchRetry | None
) -> None:
    keys = {"repository": repository, "resource": resource}
    if retry is None:
        await connection.execute(CLEAR_RETRY, keys)
    else:
        await connection.execute(SAVE_RETRY, {**keys, **asdict(retry)})


MAX_UNREADABLE = 8
# Incomplete rows that carry a refusal, newest first. The poller rewrites a standing refusal
# every poll, so a refusal that is no longer re-read has an old as_of; ``since`` drops those in SQL.
UNREADABLE = text("""
    SELECT resource, json_extract(attributes, '$.refused.status') AS status,
           MAX(as_of) AS as_of
    FROM github_resources
    WHERE repository = :repository AND NOT complete
      AND json_type(attributes, '$.refused') = 'object'
      AND (:since IS NULL OR as_of >= :since)
    GROUP BY resource, status
    ORDER BY as_of DESC, resource, status
    LIMIT :limit
""")


# The default branch's two rows, while their read has failed.
FAILING_MAIN = text("""
    SELECT resource, attributes FROM github_resources
    WHERE repository = :repository AND resource IN (:main, :main_ci) AND scope = ''
      AND NOT complete
    ORDER BY resource
""")


async def _failing_main(
    connection: AsyncConnection, repository: str, failed_since: str | None
) -> tuple[dict[str, Any], ...]:
    """The failing reads of the default branch that failed at or after ``failed_since``.

    The cutoff is on the failure's own ``last_seen``: a rate-limited poll stamps the row without
    the read having failed again.
    """
    rows = await connection.execute(
        FAILING_MAIN, {"repository": repository, "main": MAIN, "main_ci": MAIN_CI}
    )
    entries: list[dict[str, Any]] = []
    for row in rows:
        resource = GitHubResource((), complete=False, attributes=json.loads(row.attributes))
        failing = recorded_failure(resource)
        if failing is None or (failed_since is not None and failing["last_seen"] < failed_since):
            continue
        if (since := standing_failure_since(resource)) is not None:
            reason = main_failure_reason(row.resource, since)
            entries.append({"resource": row.resource, "since": since, "reason": reason})
    return tuple(entries)


async def summary(
    connection: AsyncConnection, repository: str, refusals_since: str | None = None
) -> GitHubSummary:
    opened = (await connection.execute(OPEN_COUNT, {"repository": repository})).scalar_one()
    cursor = await fetch_cursor(connection, repository, PULL_REQUESTS)
    refused = await connection.execute(
        UNREADABLE,
        {"repository": repository, "limit": MAX_UNREADABLE, "since": refusals_since},
    )
    unreadable = tuple(
        {
            "resource": row.resource,
            "status": row.status,
            "reason": refusal_reason(row.resource, row.status),
            "as_of": row.as_of,
        }
        for row in refused
    )
    marker = await fetch_cursor(connection, repository, PULL_BACKFILL)
    return GitHubSummary(
        int(opened),
        cursor.as_of if cursor is not None else None,
        unreadable,
        PullBackfill.decode(marker.watermark) if marker is not None else None,
        failing=await _failing_main(connection, repository, refusals_since),
    )


RESOURCE = text("""
    SELECT * FROM github_resources
    WHERE repository = :repository AND resource = :resource AND scope = :scope
""")
SAVE_RESOURCE = text("""
    INSERT INTO github_resources
      (repository, resource, scope, records, attributes, complete, generation, as_of)
    VALUES
      (:repository, :resource, :scope, :records, :attributes, :complete, :generation, :as_of)
    ON CONFLICT (repository, resource, scope) DO UPDATE SET records = excluded.records,
      attributes = excluded.attributes, complete = excluded.complete,
      generation = excluded.generation, as_of = excluded.as_of
""")
_DETAIL_TARGETS = """
    SELECT pr.* FROM github_pull_requests AS pr
    LEFT JOIN github_fetch_cursors AS cursor
      ON cursor.repository = pr.repository AND cursor.resource = :prefix || pr.number
    WHERE pr.repository = :repository AND pr.complete
"""
_DETAIL_ORDER_BY = "COALESCE(cursor.as_of, ''), COALESCE(cursor.generation, 0), pr.number"
_DETAIL_ORDER = f"""
    ORDER BY {_DETAIL_ORDER_BY}
    LIMIT :limit
"""
ACTIVE_DETAIL_TARGETS = text(_DETAIL_TARGETS + "AND pr.state = 'open'" + _DETAIL_ORDER)
# A PR held only for an open JUnit read has its own selection (HELD_JUNIT_TARGETS): it takes no
# terminal slot, which new merges and closes want.
TERMINAL_DETAIL_TARGETS = text(
    _DETAIL_TARGETS
    + f"""
    AND pr.state IN ('closed', 'merged')
    AND (cursor.watermark IS NULL
         OR (cursor.watermark != (pr.updated_at || ':' || pr.version)
             AND cursor.watermark NOT LIKE '{JUNIT_WAIT}%'))
    """
    # A PR released from a JUnit hold takes a slot no newer merge or close wants.
    + f"""
    ORDER BY COALESCE(cursor.watermark IN ('{JUNIT_RELEASED}', '{JUNIT_WAIT_ENDED}'), 0),
             {_DETAIL_ORDER_BY}
    LIMIT :limit
    """
)
HELD_JUNIT_TARGETS = text(
    _DETAIL_TARGETS
    + f"""
    AND pr.state IN ('closed', 'merged')
    AND cursor.watermark LIKE '{JUNIT_WAIT}%'
    """
    + _DETAIL_ORDER
)
# Heads with open JUnit lookups that no pull request reads again: no PR at them is open or lacks
# the done stamp of its detail read, and the poll did not target them (``:heads``). The terms on
# ``resource``, ``records`` and ``attributes`` (the failures kept from earlier reads) repeat the
# partial index's, which holds only rows with open lookups.
# Heads a visit left waiting come first, then those never visited, then those visited longest ago.
UNREAD_JUNIT_HEADS = text("""
    SELECT res.scope FROM github_resources AS res INDEXED BY github_checks_open_junit
    LEFT JOIN github_fetch_cursors AS visit
      ON visit.repository = res.repository AND visit.resource = :unread_prefix || res.scope
    WHERE res.repository = :repository AND res.resource = 'checks' AND (
        instr(res.records, '"junit_state": "deferred"') > 0
        OR instr(res.records, '"junit_state": "retry_deferred"') > 0
        OR instr(res.records, '"junit_state": "pending"') > 0
        OR instr(res.records, '"junit_state": "unavailable"') > 0
        OR instr(res.attributes, '"junit_state": "deferred"') > 0
        OR instr(res.attributes, '"junit_state": "retry_deferred"') > 0
        OR instr(res.attributes, '"junit_state": "pending"') > 0
        OR instr(res.attributes, '"junit_state": "unavailable"') > 0
      )
      AND res.scope NOT IN (SELECT value FROM json_each(:heads))
      AND NOT EXISTS (
        SELECT 1 FROM github_pull_requests AS pr
        LEFT JOIN github_fetch_cursors AS detail
          ON detail.repository = pr.repository AND detail.resource = :prefix || pr.number
        WHERE pr.repository = res.repository AND pr.head_sha = res.scope
          AND (pr.state = 'open' OR detail.watermark IS NULL
               OR detail.watermark != (pr.updated_at || ':' || pr.version))
      )
    ORDER BY COALESCE(visit.watermark = :next, 0) DESC, COALESCE(visit.as_of, ''), res.scope
    LIMIT :limit
""")
DETAIL_CAPACITY_EXCEEDED = text("""
    SELECT 1 FROM github_pull_requests
    WHERE repository = :repository AND state = 'open' AND complete
    LIMIT 1 OFFSET :budget
""")
PENDING_MERGE_SHAS = text("""
    SELECT pr.* FROM github_pull_requests AS pr
    LEFT JOIN github_fetch_cursors AS attempt
      ON attempt.repository = pr.repository AND attempt.resource = :prefix || pr.number
    WHERE pr.repository = :repository AND pr.complete AND pr.state = 'merged'
      AND (pr.merge_commit_sha IS NULL OR pr.merged_by IS NULL)
      AND (attempt.watermark IS NULL
           OR attempt.watermark != :exhausted || pr.updated_at || ':' || pr.version)
    ORDER BY (pr.merge_commit_sha IS NULL) DESC, (attempt.generation IS NULL) DESC,
             CASE WHEN attempt.generation IS NULL THEN pr.updated_at END DESC,
             attempt.as_of, attempt.generation, pr.number DESC
    LIMIT :limit
""")

OPEN_PULLS = text(
    "SELECT * FROM github_pull_requests WHERE repository = :repository "
    "AND complete AND state = 'open' ORDER BY number"
)


async def open_pulls(connection: AsyncConnection, repository: str) -> tuple[PullRequest, ...]:
    rows = await connection.execute(OPEN_PULLS, {"repository": repository})
    return tuple(pull_from_row(row) for row in rows)


async def detail_capacity_exceeded(connection: AsyncConnection, repository: str) -> bool:
    rows = await connection.execute(
        DETAIL_CAPACITY_EXCEEDED, {"repository": repository, "budget": ACTIVE_PULL_DETAIL_BUDGET}
    )
    return rows.first() is not None


async def github_resource(
    connection: AsyncConnection, repository: str, resource: str, scope: str
) -> GitHubResource | None:
    row = (
        await connection.execute(
            RESOURCE, {"repository": repository, "resource": resource, "scope": scope}
        )
    ).first()
    if row is None:
        return None
    return resource_from_row(row)


def resource_from_row(row: Row[Any]) -> GitHubResource:
    return GitHubResource(
        tuple(GitHubRecord(**record) for record in json.loads(row.records)),
        bool(row.complete),
        json.loads(row.attributes),
        row.generation,
        row.as_of,
    )


async def save_github_resource(
    connection: AsyncConnection, repository: str, resource: str, scope: str, result: GitHubResource
) -> None:
    await connection.execute(
        SAVE_RESOURCE,
        {
            "repository": repository,
            "resource": resource,
            "scope": scope,
            "records": json.dumps([asdict(record) for record in result.records]),
            "attributes": json.dumps(result.attributes),
            "complete": result.complete,
            "generation": result.generation,
            "as_of": result.as_of,
        },
    )


PULLS_AT_HEADS = text("""
    SELECT * FROM github_pull_requests
    WHERE repository = :repository AND head_sha IN (SELECT value FROM json_each(:heads))
""")
LAST_JOB_LOG = text("""
    SELECT scope FROM github_resources
    WHERE repository = :repository AND resource = :resource
    ORDER BY scope DESC
    LIMIT 1
""")
# The primary key's range gives the page; the log's text stays in SQLite.
KEPT_JOB_LOGS = text("""
    SELECT scope, as_of, json_extract(attributes, '$.pull_head_sha') AS pull_head,
      json_extract(attributes, '$.run') AS run
    FROM github_resources
    WHERE repository = :repository AND resource = :resource
      AND scope > :after AND scope <= :until
    ORDER BY scope
    LIMIT :limit
""")
MARK_JOB_LOG = text("""
    UPDATE github_resources SET as_of = :as_of
    WHERE repository = :repository AND resource = :resource AND scope = :scope
""")
DELETE_JOB_LOG = text("""
    DELETE FROM github_resources
    WHERE repository = :repository AND resource = :resource AND scope = :scope
""")


async def pulls_at_heads(
    connection: AsyncConnection, repository: str, heads: Collection[str]
) -> tuple[PullRequest, ...]:
    rows = await connection.execute(
        PULLS_AT_HEADS, {"repository": repository, "heads": json.dumps(sorted(heads))}
    )
    return tuple(pull_from_row(row) for row in rows)


async def last_job_log(connection: AsyncConnection, repository: str) -> str:
    rows = await connection.execute(LAST_JOB_LOG, {"repository": repository, "resource": JOB_LOGS})
    return rows.scalar_one_or_none() or ""


async def kept_job_logs(
    connection: AsyncConnection, repository: str, after: str, until: str, limit: int
) -> tuple[KeptLog, ...]:
    rows = await connection.execute(
        KEPT_JOB_LOGS,
        {
            "repository": repository,
            "resource": JOB_LOGS,
            "after": after,
            "until": until,
            "limit": limit,
        },
    )
    return tuple(KeptLog(row.scope, row.pull_head, row.run, row.as_of) for row in rows)


async def mark_job_log(
    connection: AsyncConnection, repository: str, scope: str, unreachable_since: str
) -> None:
    await connection.execute(
        MARK_JOB_LOG,
        {
            "repository": repository,
            "resource": JOB_LOGS,
            "scope": scope,
            "as_of": unreachable_since,
        },
    )


async def delete_job_log(connection: AsyncConnection, repository: str, scope: str) -> None:
    await connection.execute(
        DELETE_JOB_LOG, {"repository": repository, "resource": JOB_LOGS, "scope": scope}
    )


async def github_pull_targets(
    connection: AsyncConnection, repository: str
) -> tuple[PullRequest, ...]:
    keys = {"repository": repository, "prefix": PULL_DETAIL_ATTEMPT_PREFIX}
    active = await connection.execute(
        ACTIVE_DETAIL_TARGETS, {**keys, "limit": ACTIVE_PULL_DETAIL_BUDGET}
    )
    terminal = await connection.execute(
        TERMINAL_DETAIL_TARGETS, {**keys, "limit": TERMINAL_PULL_DETAIL_BUDGET}
    )
    return tuple(pull_from_row(row) for rows in (active, terminal) for row in rows)


async def github_held_pull_targets(
    connection: AsyncConnection, repository: str
) -> tuple[PullRequest, ...]:
    rows = await connection.execute(
        HELD_JUNIT_TARGETS,
        {
            "repository": repository,
            "prefix": PULL_DETAIL_ATTEMPT_PREFIX,
            "limit": HELD_JUNIT_PULL_BUDGET,
        },
    )
    return tuple(pull_from_row(row) for row in rows)


async def github_unread_junit_heads(
    connection: AsyncConnection, repository: str, targeted: Collection[str]
) -> tuple[str, ...]:
    rows = await connection.execute(
        UNREAD_JUNIT_HEADS,
        {
            "repository": repository,
            "prefix": PULL_DETAIL_ATTEMPT_PREFIX,
            "unread_prefix": UNREAD_HEAD_PREFIX,
            "next": UNREAD_HEAD_NEXT,
            "heads": json.dumps(sorted(targeted)),
            "limit": UNREAD_JUNIT_HEAD_BUDGET,
        },
    )
    return tuple(row.scope for row in rows)


async def github_pending_merge_shas(
    connection: AsyncConnection, repository: str, as_of: str, limit: int
) -> tuple[PullRequest, ...]:
    rows = await connection.execute(
        PENDING_MERGE_SHAS,
        {
            "repository": repository,
            "prefix": MERGE_SHA_ATTEMPT_PREFIX,
            "exhausted": MERGE_SHA_EXHAUSTED,
            "limit": limit,
        },
    )
    return tuple(pull_from_row(row) for row in rows)


LIST_PULLS = text("""
    SELECT pr.*,
      (SELECT res.attributes FROM github_resources AS res
        WHERE res.repository = pr.repository AND res.resource = :labels
          AND res.scope = CAST(pr.number AS TEXT) AND res.complete) AS label_attributes,
      (SELECT ev.fields FROM merge_verdicts AS verdict
        JOIN events AS ev ON ev.seq = verdict.event_seq
        WHERE verdict.repository = pr.repository AND verdict.number = pr.number
       ) AS verdict_fields
    FROM github_pull_requests AS pr
    WHERE pr.repository = :repository AND pr.complete
      AND (:state IS NULL OR pr.state = :state)
    ORDER BY pr.number DESC
    LIMIT :limit OFFSET :offset
""")


async def list_pulls(
    connection: AsyncConnection, repository: str, state: str | None, offset: int, limit: int
) -> list[PullListing]:
    rows = await connection.execute(
        LIST_PULLS,
        {
            "repository": repository,
            "state": state,
            "offset": offset,
            "limit": limit,
            "labels": LABELS,
        },
    )
    page = list(rows)
    lanes = await lanes_for_pulls(
        connection, [row.number for row in page], sorted({row.branch for row in page})
    )
    return [_listing(row, lanes) for row in page]


def _listing(row: Row[Any], lanes: list[Lane]) -> PullListing:
    pull = pull_from_row(row)
    labels: tuple[str, ...] | None = None
    if row.label_attributes is not None:
        recorded: Any = json.loads(row.label_attributes).get("labels")
        if isinstance(recorded, dict):
            labels = tuple(sorted(str(name) for name in recorded))  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
    verdict: str | None = None
    refusals: tuple[str, ...] = ()
    if row.verdict_fields is not None:
        fields: Any = json.loads(row.verdict_fields)
        if fields.get("head_sha") == pull.head_sha:
            verdict = fields.get("verdict")
            if verdict == "REFUSE":
                refusals = tuple(str(reason.get("code")) for reason in fields.get("reasons", []))
    lane = owning_lane(pull, lanes)
    return PullListing(pull, lane.id if lane else None, labels, verdict, refusals)
