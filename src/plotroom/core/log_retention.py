"""How long a failing job's kept log stays, and the sweep that deletes it.

A log is reachable while its job is on the current head of an open pull request (the head the
log carries), or in a red-main item that has not cleared, acknowledged or not: a job the item
lists, or any job of the item's run. A log that has been unreachable for ``LOG_GRACE`` is
deleted. The sweep follows the detail pass, so what that pass downloads for is reachable by the
time its logs are judged.

The sweep reads only what the store holds, never a log's text, and looks at no more than
``SWEEP_BATCH`` logs at a time. A round goes through the logs there were when it began, so logs
kept during it wait for the next one and cannot keep it from ending. A kept log's resource
``as_of`` is empty while it is reachable; once a sweep finds it unreachable it holds that
moment, and the grace period is counted from there, or from a later change of a pull request at
the log's head, which may have been reopened and closed again between two looks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from plotroom.core.events import format_time
from plotroom.core.github import FetchCursor
from plotroom.core.main_red import MAIN_RED
from plotroom.core.merge_gate import observation_time

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork

LOG_GRACE = timedelta(hours=24)
SWEEP_BATCH = 50
LOG_SWEEP = "job_log_sweep"  # the fetch cursor that holds where the sweep left off


@dataclass(frozen=True)
class KeptLog:
    """What the sweep reads of one kept log."""

    scope: str  # the job id, as the log's resource scope
    pull_head: str | None  # the head a pull request's log was kept at
    run: str | None  # the run a log was kept from; a red-main log's is ``run/attempt``
    unreachable_since: str  # empty until a sweep finds the log unreachable


async def sweep_job_logs(uow: UnitOfWork, repository: str) -> None:
    """Look at the next batch of kept logs: mark, unmark or delete each."""
    cursor = await uow.fetch_cursor(repository, LOG_SWEEP)
    place = cursor.watermark if cursor is not None else ""
    after, _, until = place.partition(" ")  # the round's last log seen, and its last log
    if not until:
        after, until = "", await uow.last_job_log(repository)
    logs = await uow.kept_job_logs(repository, after, until, SWEEP_BATCH)
    if logs:
        await _judge(uow, repository, logs)
    more = len(logs) == SWEEP_BATCH and logs[-1].scope != until
    position = f"{logs[-1].scope} {until}" if more else ""
    if position != place:
        await uow.save_fetch_cursor(
            repository, LOG_SWEEP, FetchCursor(position, format_time(uow.now()), 1)
        )


async def _judge(uow: UnitOfWork, repository: str, logs: tuple[KeptLog, ...]) -> None:
    open_heads: set[str] = set()
    changed: dict[str, datetime] = {}  # head -> the latest change of a pull request at it
    heads = {log.pull_head for log in logs if log.pull_head is not None}
    for pull in await uow.pulls_at_heads(repository, heads):
        if pull.state == "open":
            open_heads.add(pull.head_sha)
        if (updated := observation_time(pull.updated_at)) is not None:
            changed[pull.head_sha] = max(updated, changed.get(pull.head_sha, updated))
    runs = await uow.active_item_subjects(MAIN_RED)
    listed: set[str] = set()
    for run in runs:
        item = await uow.active_item(MAIN_RED, run)
        if item is not None:
            listed.update(str(job["id"]) for job in item.context["jobs"])
    now = uow.now()
    for log in logs:
        since = observation_time(log.unreachable_since)
        if log.pull_head in open_heads or log.run in runs or log.scope in listed:
            if log.unreachable_since:
                await uow.mark_job_log(repository, log.scope, "")
        elif since is None:
            await uow.mark_job_log(repository, log.scope, format_time(now))
        elif now - max(since, changed.get(log.pull_head or "", since)) >= LOG_GRACE:
            await uow.delete_job_log(repository, log.scope)
