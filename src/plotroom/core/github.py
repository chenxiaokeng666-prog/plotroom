"""Typed GitHub facts and their project pull request projection."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from plotroom.core.checklists import HeadMove
from plotroom.core.events import FieldSpec, NewEvent
from plotroom.core.github_projection import (
    ASK_COMMENT_HISTORY,
    COMMENTS,
    FILES,
    ISSUES,
    GitHubRecord,
    GitHubResource,
    apply_resource,
    ask_history_version,
    projected_issues,
)
from plotroom.core.lanes import infer_lane, reconcile_active_lane_merge, refresh_ready_lanes

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork

PULL_REQUESTS = "pull_requests"
PULL_BACKFILL = "pull_backfill"
# What snapshot().github.as_of measures. Each pull request row also carries its own as_of.
GITHUB_AS_OF_IS = "the last completed pull request list poll"
SNAPSHOT_HEALTH = "snapshot_health"
DETAILS = "details"
RATE_FLOOR = "rate_floor"  # a hold until the limit resets, kept so a restart does not spend it
PULL_DETAIL_ATTEMPT_PREFIX = "pull_details/"
JUNIT_WAIT = "waiting-for-junit:"  # the detail mark of a merged PR whose JUnit reads are open
REVIEW_WAIT = "waiting-for-review"  # the same, of one whose merge is not yet judged
# The marks of a merged PR released from its JUnit hold, its reads ended or its passes used up.
# Its next full read, in a terminal slot after newer merges and closes, stamps it. After a release
# that read holds it again if its checks reopened; after its passes are used up it never does.
JUNIT_RELEASED = "junit-wait-released"
JUNIT_WAIT_ENDED = "junit-wait-ended"
ACTIVE_PULL_DETAIL_BUDGET = 17
TERMINAL_PULL_DETAIL_BUDGET = 2
# Merged PRs held for JUnit reads, selected a poll; they are read only while their lookups last.
HELD_JUNIT_PULL_BUDGET = 16
# Heads no pull request reads again that still have open JUnit lookups: how many a poll reads, and
# the attempts a head gets before its open checks are closed. A head's fetch cursor holds the
# attempts it has spent as ``generation - 1``, since a generation is at least 1.
UNREAD_JUNIT_HEAD_BUDGET = 4
MAX_UNREAD_HEAD_ATTEMPTS = 3
UNREAD_HEAD_PREFIX = "unread_head/"
UNREAD_HEAD_NEXT = "next"  # the mark of a head a visit left waiting and unspent: read it first
MERGE_SHA_ATTEMPT_PREFIX = "pull_merge_sha/"
MERGE_SHA_EXHAUSTED = "exhausted:"
MAX_MERGE_SHA_ATTEMPTS = 5
PR_OPENED = "github.pr_opened"
PR_MERGED = "github.pr_merged"
PR_CLOSED = "github.pr_closed"
PR_REOPENED = "github.pr_reopened"
PR_HEAD_CHANGED = "github.pr_head_changed"
PR_KINDS = (PR_OPENED, PR_MERGED, PR_CLOSED, PR_REOPENED, PR_HEAD_CHANGED)
PR_FIELDS = (
    FieldSpec("repository", "str"),
    FieldSpec("number", "int"),
    FieldSpec("branch", "str"),
    FieldSpec("head_sha", "str"),
    FieldSpec("head_repository", "str", required=False),
    FieldSpec("state", "str"),
    FieldSpec("updated_at", "str"),
)


class ReadInterrupted(Exception):
    """A provider read was stopped before its request (a woken poll reached its limit).

    It is not a failed read: whatever was being read or confirmed records nothing, and the stop
    reaches the work that started it.
    """


@dataclass(frozen=True)
class ObservedPull:
    number: int
    branch: str
    head_sha: str
    head_repository: str | None
    state: Literal["open", "closed", "merged"]
    updated_at: str
    body: str
    draft: bool | None = False
    merge_commit_sha: str | None = None
    merged_at: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class PullRequest:
    repository: str
    number: int
    branch: str
    head_sha: str
    head_repository: str | None
    state: str
    updated_at: str
    as_of: str
    complete: bool
    version: int
    draft: bool | None = False
    merge_commit_sha: str | None = None
    merged_at: str | None = None
    merged_by: str | None = None
    # None means unknown (not read yet); False means GitHub auto-merge was not armed at the merge.
    auto_merge_armed: bool | None = None
    auto_merge_by: str | None = None
    auto_merge_at: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class MergeRecord:
    """What one provider read says about a merged pull request's merge.

    ``merged_by`` is None when GitHub has not returned the merger yet, or no longer can (a
    deleted account); the record stays pending until it does or the attempts run out.
    """

    merge_sha: str | None
    merged_at: str | None
    merged_by: str | None
    auto_merge_armed: bool
    auto_merge_by: str | None = None
    auto_merge_at: str | None = None


@dataclass(frozen=True)
class FetchCursor:
    watermark: str
    as_of: str
    generation: int


@dataclass(frozen=True)
class FetchRetry:
    until: str
    next_backoff: int


@dataclass(frozen=True)
class PullBackfill:
    """How far a full pull request walk has got. It rides one fetch cursor's watermark."""

    pages_done: int
    pages_total: int | None
    pulls_seen: int

    def encode(self) -> str:
        total = "" if self.pages_total is None else str(self.pages_total)
        return f"{self.pages_done}/{total}/{self.pulls_seen}"

    @staticmethod
    def decode(watermark: str) -> PullBackfill | None:
        """The progress a cursor records; an empty or unreadable watermark means no walk."""
        try:
            done, total, seen = watermark.split("/")
            return PullBackfill(int(done), int(total) if total else None, int(seen))
        except ValueError:
            return None

    def render(self) -> dict[str, int | None]:
        return {
            "pages_done": self.pages_done,
            "pages_total": self.pages_total,
            "pulls_seen": self.pulls_seen,
        }


@dataclass(frozen=True)
class GitHubSummary:
    open_prs: int
    as_of: str | None
    unreadable: tuple[dict[str, Any], ...] = ()
    backfill: PullBackfill | None = None
    age_seconds: int | None = None  # how old ``as_of`` is when the board is read
    holding_until: str | None = None  # the poller is held under its rate-limit floor until then
    failing: tuple[dict[str, Any], ...] = ()  # reads of the default branch that keep failing
    # When this process last started a poll woken by a signed webhook delivery.
    last_webhook_poll_at: str | None = None


def valid_git_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def merge_record_complete(pull: PullRequest) -> bool:
    """True once the merge commit and the merger are both recorded."""
    return pull.merge_commit_sha is not None and pull.merged_by is not None


async def apply_merge_sha_backfill(
    uow: UnitOfWork,
    target: PullRequest,
    record: MergeRecord | None,
    as_of: str,
    *,
    exhaust: bool = True,
) -> bool:
    """Record one read attempt; return True when it ends the retries for this revision.

    The attempt count is the cursor generation. An end state rides the watermark and names the
    revision it was recorded for, so a PR that later changes is selected again with a fresh count.
    A failure that says nothing about the PR (rate limit, refusal, transport error, timeout)
    passes ``exhaust=False``: it is an attempt, but never ends the retries.

    A read that returns only part of the record (the merge commit but not the merger yet) saves
    what it has and counts as an attempt; a later read completes the rest.
    """
    resource = f"{MERGE_SHA_ATTEMPT_PREFIX}{target.number}"
    prior = await uow.fetch_cursor(target.repository, resource)
    if prior is not None and prior.watermark.startswith(MERGE_SHA_EXHAUSTED):
        generation = 1  # selected again only because the PR changed since the end state
    else:
        generation = prior.generation + 1 if prior else 1
    current = await uow.pull_request(target.repository, target.number)
    merged = current
    if (
        record is not None
        and current is not None
        and current.complete
        and current.state == "merged"
        and current.head_sha == target.head_sha
    ):
        merged = _with_merge_record(current, record)
    ended = (
        exhaust
        and not (merged is not None and merge_record_complete(merged))
        and generation >= MAX_MERGE_SHA_ATTEMPTS
    )
    await uow.save_fetch_cursor(
        target.repository,
        resource,
        FetchCursor(
            f"{MERGE_SHA_EXHAUSTED}{target.updated_at}:{target.version}" if ended else "",
            max(as_of, prior.as_of) if prior else as_of,
            generation,
        ),
    )
    if merged is not None and merged != current:
        await uow.save_pull_request(merged, merge_sha_only=True)
    return ended


def _with_merge_record(current: PullRequest, record: MergeRecord) -> PullRequest:
    """Add what the read found to the row, never replacing a value the row already has."""
    return replace(
        current,
        merge_commit_sha=current.merge_commit_sha
        or (record.merge_sha if valid_git_sha(record.merge_sha) else None),
        merged_at=current.merged_at or record.merged_at,
        merged_by=current.merged_by or record.merged_by,
        auto_merge_armed=record.auto_merge_armed,
        auto_merge_by=record.auto_merge_by,
        auto_merge_at=record.auto_merge_at,
    )


async def apply_pull_poll(
    uow: UnitOfWork,
    repository: str,
    baseline: FetchCursor | None,
    pulls: tuple[ObservedPull, ...],
    as_of: str,
    *,
    merges: frozenset[HeadMove] = frozenset(),
    keep_generation: bool = False,
) -> bool:
    """Project an incremental list poll and move the list cursor.

    ``keep_generation`` keeps the cursor's generation, which counts scheduled cycles toward the
    next full walk, so polls woken between cycles do not bring walks forward.
    """
    watermark = max((pull.updated_at for pull in pulls), default="")
    if baseline is not None:
        watermark = max(baseline.watermark, watermark)
    generation = 1 if baseline is None else baseline.generation + (0 if keep_generation else 1)
    cursor = FetchCursor(watermark, as_of, generation)
    return await apply_pull_page(
        uow,
        repository,
        baseline,
        pulls,
        as_of,
        initial=baseline is None,
        cursor=cursor,
        merges=merges,
    )


async def apply_pull_page(
    uow: UnitOfWork,
    repository: str,
    expected: FetchCursor | None,
    pulls: tuple[ObservedPull, ...],
    as_of: str,
    *,
    initial: bool,
    cursor: FetchCursor | None = None,
    progress: PullBackfill | None = None,
    merges: frozenset[HeadMove] = frozenset(),
) -> bool:
    """Project one page of a pull request walk; return False when the cursor moved meanwhile.

    The list cursor is saved only when ``cursor`` is given: at the end of a walk, or when a walk
    that has a baseline crosses the incremental floor. ``progress`` is recorded beside it, and
    its absence clears the marker of a walk in progress.
    """
    if await uow.fetch_cursor(repository, PULL_REQUESTS) != expected:
        return False
    branches: set[str] = set()
    for observed in pulls:
        await _project_pull(uow, repository, observed, as_of, branches, initial=initial)
    for branch in sorted(branches):
        await refresh_ready_lanes(uow, repository, branch, merges)
    await save_pull_backfill(uow, repository, progress, as_of)
    if cursor is not None:
        await uow.save_fetch_cursor(repository, PULL_REQUESTS, cursor)
        await uow.save_fetch_retry(repository, PULL_REQUESTS, None)
    return True


async def apply_pull_read(
    uow: UnitOfWork,
    repository: str,
    observed: ObservedPull,
    as_of: str,
    *,
    merges: frozenset[HeadMove] = frozenset(),
) -> None:
    """Project one pull request read on demand, leaving the list walk's cursors alone."""
    branches: set[str] = set()
    await _project_pull(uow, repository, observed, as_of, branches, initial=False)
    for branch in sorted(branches):
        await refresh_ready_lanes(uow, repository, branch, merges)


async def save_pull_backfill(
    uow: UnitOfWork, repository: str, progress: PullBackfill | None, as_of: str
) -> None:
    """Record walk progress; ``None`` clears it (an empty watermark is the cleared marker)."""
    prior = await uow.fetch_cursor(repository, PULL_BACKFILL)
    if progress is None and (prior is None or not prior.watermark):
        return
    await uow.save_fetch_cursor(
        repository,
        PULL_BACKFILL,
        FetchCursor(
            "" if progress is None else progress.encode(),
            as_of,
            prior.generation + 1 if prior is not None else 1,
        ),
    )


def _changes(current: PullRequest | None, observed: ObservedPull) -> tuple[str, ...]:
    by_state = {
        "open": PR_OPENED if current is None else PR_REOPENED,
        "closed": PR_CLOSED,
        "merged": PR_MERGED,
    }
    if current is None:
        return (by_state[observed.state],)
    changes: list[str] = []
    if (current.branch, current.head_sha, current.head_repository) != (
        observed.branch,
        observed.head_sha,
        observed.head_repository,
    ):
        changes.append(PR_HEAD_CHANGED)
    if current.state != observed.state:
        changes.append(by_state[observed.state])
    return tuple(changes)


async def _project_pull(
    uow: UnitOfWork,
    repository: str,
    observed: ObservedPull,
    as_of: str,
    branches: set[str],
    *,
    initial: bool,
) -> None:
    current = await uow.pull_request(repository, observed.number)
    if current is not None and (
        current.updated_at > observed.updated_at
        or (current.state == "merged" and observed.state != "merged")
    ):
        return
    await uow.index_pull_body(repository, observed.number, observed.body)
    changes = _changes(current, observed)
    previous_version = current.version if current is not None else 0
    projected = PullRequest(
        repository,
        observed.number,
        observed.branch,
        observed.head_sha,
        observed.head_repository,
        observed.state,
        observed.updated_at,
        as_of,
        True,
        previous_version + len(changes),
        observed.draft,
        current.merge_commit_sha
        if current is not None and current.merge_commit_sha is not None
        else observed.merge_commit_sha,
        (current.merged_at if current is not None and current.merged_at else observed.merged_at),
        current.merged_by if current is not None else None,
        current.auto_merge_armed if current is not None else None,
        current.auto_merge_by if current is not None else None,
        current.auto_merge_at if current is not None else None,
        observed.title,
    )
    if current is not None and current.head_sha != projected.head_sha:
        files = await uow.github_resource(repository, FILES, str(projected.number))
        if files is not None and files.attributes.get("head_sha") is not None:
            await apply_resource(
                uow,
                repository,
                FILES,
                str(projected.number),
                GitHubResource((), complete=False, attributes={"head_sha": None}),
                as_of,
            )
    if not changes:
        if current != projected:
            await uow.save_pull_request(projected)
            if current is not None and current.updated_at != projected.updated_at:
                # A retarget changes the diff and keeps the head: the file list read before it
                # no longer confirms an overlap.
                uow.pull_overlaps_changed()
        return
    if current is not None and current.head_repository == repository:
        branches.add(current.branch)
    if projected.head_repository == repository:
        branches.add(projected.branch)
    if PR_MERGED in changes and (not initial or current is not None):
        await reconcile_active_lane_merge(uow, projected)
    lane_id = (
        await infer_lane(uow, branch=projected.branch)
        if projected.head_repository == repository
        else None
    )
    fields = {
        "repository": repository,
        "number": projected.number,
        "branch": projected.branch,
        "head_sha": projected.head_sha,
        "state": projected.state,
        "updated_at": projected.updated_at,
    }
    if projected.head_repository is not None:
        fields["head_repository"] = projected.head_repository
    for version, kind in enumerate(changes, start=previous_version + 1):
        uid = f"{repository}#{projected.number}@{version}:{projected.updated_at}"
        await uow.append(NewEvent("github", kind, uid, fields, observed.body, lane_id))
    await uow.save_pull_request(projected, historical=initial and current is None)
    uow.pull_overlaps_changed()


async def apply_comments(
    uow: UnitOfWork,
    repository: str,
    baseline: FetchCursor | None,
    comments: tuple[GitHubRecord, ...],
    watermark: str,
    as_of: str,
    *,
    cursor_resource: str = COMMENTS,
) -> None:
    if await uow.fetch_cursor(repository, cursor_resource) != baseline:
        return
    await _apply_comment_records(uow, repository, comments, as_of)
    await uow.save_fetch_cursor(
        repository,
        cursor_resource,
        FetchCursor(watermark, as_of, baseline.generation + 1 if baseline else 1),
    )


async def _apply_comment_records(
    uow: UnitOfWork, repository: str, comments: tuple[GitHubRecord, ...], as_of: str
) -> None:
    for comment in comments:
        prior = await uow.github_resource(repository, COMMENTS, comment.key)
        if prior and prior.records[0].fields["updated_at"] > comment.fields["updated_at"]:
            continue
        if prior is None or prior.records != (comment,):
            await apply_resource(
                uow, repository, COMMENTS, comment.key, GitHubResource((comment,)), as_of
            )


async def apply_ask_comment_history(
    uow: UnitOfWork,
    repository: str,
    number: int,
    version: str,
    comments: tuple[GitHubRecord, ...],
    as_of: str,
) -> None:
    issue = projected_issues(await uow.github_resource(repository, ISSUES)).get(number)
    if issue is None or ask_history_version(issue) != (version, len(comments)):
        return
    await _apply_comment_records(uow, repository, comments, as_of)
    await uow.save_github_resource(
        repository,
        ASK_COMMENT_HISTORY,
        str(number),
        GitHubResource(
            (),
            attributes={
                "version": version,
                "comment_ids": [row.fields["id"] for row in comments],
            },
            as_of=as_of,
        ),
    )
