"""How long a failing job's kept log stays, and the sweep that deletes it.

A log is reachable while its job is on the current head of an open pull request (the head the
log carries), or in a red-main item that has not cleared, acknowledged or not: a job the item
lists, or any job of the item's run. A log that has been unreachable for ``LOG_GRACE`` is
deleted. The reachable set covers everything the poller downloads, so the sweep never deletes a
log that the poller would then fetch again.

The sweep reads only what the store holds, never a log's text, and looks at no more than
``SWEEP_BATCH`` logs at a time, going through all of them in turn. A kept log's resource
``as_of`` is empty while it is reachable; once a sweep finds it unreachable it holds that
moment, and the grace period is counted from there.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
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
    after = cursor.watermark if cursor is not None else ""
    logs = await uow.kept_job_logs(repository, after, SWEEP_BATCH)
    if not logs and after:
        logs = await uow.kept_job_logs(repository, "", SWEEP_BATCH)
    now = uow.now()
    if logs:
        heads = {pull.head_sha for pull in await uow.open_pulls(repository)}
        runs = await uow.active_item_subjects(MAIN_RED)
        listed: set[str] = set()
        for run in runs:
            item = await uow.active_item(MAIN_RED, run)
            if item is not None:
                listed.update(str(job["id"]) for job in item.context["jobs"])
        for log in logs:
            since = observation_time(log.unreachable_since)
            if log.pull_head in heads or log.run in runs or log.scope in listed:
                if log.unreachable_since:
                    await uow.mark_job_log(repository, log.scope, "")
            elif since is None:
                await uow.mark_job_log(repository, log.scope, format_time(now))
            elif now - since >= LOG_GRACE:
                await uow.delete_job_log(repository, log.scope)
    # A full batch may have more behind it; anything less ends the round.
    position = logs[-1].scope if len(logs) == SWEEP_BATCH else ""
    if position != after:
        await uow.save_fetch_cursor(
            repository, LOG_SWEEP, FetchCursor(position, format_time(now), 1)
        )
