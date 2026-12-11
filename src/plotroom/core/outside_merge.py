"""Judge a merge made outside the gate by what its checks said when it happened.

With ``controller_merges`` off, people and GitHub's auto-merge merge pull requests themselves, so
a merge with no open offer is the ordinary case. One is worth a person's look only when it went
past something: a check that had failed or not finished, or an unresolved review thread. What
the checks said at the merge can be told only from evidence read after it, so a merge waits
here, in the project's store, until that read arrives.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

from plotroom.core.events import FieldSpec, NewEvent, format_time
from plotroom.core.github import FetchCursor
from plotroom.core.github_projection import (
    CHECKS,
    COMMIT_STATUSES,
    THREADS,
    GitHubRecord,
    GitHubResource,
    unresolved_threads,
)
from plotroom.core.merge_flakes import prior_check_failures
from plotroom.core.merge_gate import (
    FAIL_CONCLUSIONS,
    PASS_CONCLUSIONS,
    GatePolicy,
    commit_status_buckets,
    observation_time,
)

if TYPE_CHECKING:
    from plotroom.core.github import PullRequest
    from plotroom.core.unit_of_work import UnitOfWork

OUTSIDE_GATE_MERGE = "outside_gate_merge"
MERGE_REVIEWED = "core.merge_reviewed"
REVIEW_FIELDS = (
    FieldSpec("repository", "str"),
    FieldSpec("number", "int"),
    FieldSpec("head_sha", "str"),
    FieldSpec("merge_sha", "str"),
    FieldSpec("outcome", "str"),
    FieldSpec("detail", "str"),
)
PENDING_REVIEWS = "merge_reviews"  # the fetch cursor that holds the merges waiting to be judged
# How long a merge waits for readable evidence before a person is asked to look instead.
REVIEW_DEADLINE = timedelta(hours=1)
SWEEP_BATCH = 20  # standing items a tick judges again, so a backlog does not fill each tick
SWEEP_PLACE = "outside_merge_sweep"  # the fetch cursor that holds where the sweep left off

type Outcome = Literal[
    "passed", "checks_failed", "checks_unfinished", "threads_unresolved", "unreadable"
]
type _Bucket = Literal["pass", "fail", "unfinished"]
_WORST: dict[_Bucket, int] = {"pass": 0, "unfinished": 1, "fail": 2}


@dataclass(frozen=True)
class MergeReview:
    outcome: Outcome
    detail: str


def _read_since(resource: GitHubResource | None, merged: float) -> bool:
    if resource is None or not resource.complete:
        return False
    observed = observation_time(resource.as_of)
    return observed is not None and observed.timestamp() >= merged


def _completed_by(run: GitHubRecord, merged: float) -> float | None:
    completed = run.details.get("completed_at")
    if run.fields.get("status") != "completed" or completed is None or completed > merged:
        return None
    return completed


def _bucket_at_merge(runs: list[GitHubRecord], merged: float) -> _Bucket | None:
    """What one check said at the merge; None when it did not exist until after it."""
    done = [(at, run) for run in runs if (at := _completed_by(run, merged)) is not None]
    if not done:
        later = all(run.details.get("started_at", merged - 1) >= merged for run in runs)
        return None if later else "unfinished"
    _, latest = max(done, key=lambda entry: (entry[0], entry[1].fields["id"]))
    if any(
        run.fields["id"] > latest.fields["id"]
        and run.details.get("started_at", merged) < merged
        and _completed_by(run, merged) is None
        for run in runs
    ):
        return "unfinished"  # a rerun was under way
    conclusion = latest.fields.get("conclusion")
    if conclusion in PASS_CONCLUSIONS:
        return "pass"
    return "fail" if conclusion in FAIL_CONCLUSIONS else "unfinished"


def _worst(found: dict[str, _Bucket], name: str, bucket: _Bucket) -> None:
    if name not in found or _WORST[bucket] > _WORST[found[name]]:
        found[name] = bucket


def review_merge(
    pull: PullRequest,
    checks: GitHubResource | None,
    statuses: GitHubResource | None,
    threads: GitHubResource | None,
    policy: GatePolicy,
    *,
    statuses_as_read: bool = False,
) -> MergeReview:
    """Whether the merge went past a failed or unfinished check, or an unresolved thread.

    ``required_checks`` names the checks that count; without it every check that existed at the
    merge does, except those in ``ignore_checks``. Review threads are as read after the merge:
    GitHub keeps no record of what they were at the merge itself. ``statuses_as_read`` takes the
    commit statuses as last read, for a merge that nothing will read them for again.
    """
    merge_time = None if pull.merged_at is None else observation_time(pull.merged_at)
    if merge_time is None:
        return MergeReview("unreadable", "the merge time is not known")
    merged = merge_time.timestamp()
    if checks is None or not _read_since(checks, merged):
        return MergeReview("unreadable", "the checks have not been read since the merge")
    if (
        threads is None
        or not _read_since(threads, merged)
        or threads.attributes.get("head_sha") != pull.head_sha
    ):
        return MergeReview("unreadable", "the review threads have not been read since the merge")
    runs: dict[tuple[str, int | None], list[GitHubRecord]] = {}
    # A run GitHub later updated in place (a re-run under the same ID) keeps its earlier failure
    # in the read's history; both observations count, ordered by when each completed.
    for run in (*checks.records, *prior_check_failures(checks)):
        if run.kind == "check_run" and run.fields.get("head_sha") == pull.head_sha:
            runs.setdefault((run.fields["name"], run.details.get("app_id")), []).append(run)
    found: dict[str, _Bucket] = {}
    for (name, _), same in runs.items():
        if (bucket := _bucket_at_merge(same, merged)) is not None:
            _worst(found, name, bucket)
    reported = None
    if (
        statuses is not None
        and statuses.complete
        and statuses.attributes.get("head_sha") == pull.head_sha
    ):
        # The list holds every report: a context is judged by its latest at the merge, so a
        # success reported afterward hides nothing. A report with no recorded time counts.
        by_then = tuple(
            row for row in statuses.records if row.details.get("created_at", merged) <= merged
        )
        reported = commit_status_buckets(replace(statuses, records=by_then))
    current = reported is not None and (statuses_as_read or _read_since(statuses, merged))
    # Every context counts without ``required_checks``, so a merge waits for its statuses. The
    # sweep of earlier items (``statuses_as_read``) waits only with a minimum, as before: an
    # earlier version read no statuses without one, and nothing will read them now.
    if (
        not current
        and not policy.required_checks
        and (not statuses_as_read or policy.min_checks is not None)
    ):
        return MergeReview("unreadable", "the commit statuses have not been read since the merge")
    contexts: dict[str, _Bucket] = {}
    for context, state in reported or ():
        said: _Bucket = "pass" if state == "pass" else "fail" if state == "fail" else "unfinished"
        _worst(contexts, context, said)
    check_names = set(found)
    if required := policy.required_checks:
        for name in required:
            listed = [held for held in contexts if held.casefold() == name.casefold()]
            if not current and (listed or name not in found):
                return MergeReview("unreadable", "the commit statuses have not been read since")
            for held in listed:
                _worst(found, name, contexts[held])
            if name not in found:
                found[name] = "unfinished"
        judged = {name: found[name] for name in required}
    else:
        if current:
            for context, bucket in contexts.items():
                _worst(found, context, bucket)
        judged = {
            name: bucket for name, bucket in found.items() if name not in policy.ignore_checks
        }
    outcomes: tuple[tuple[_Bucket, Outcome, str], ...] = (
        ("fail", "checks_failed", "failed at the merge"),
        ("unfinished", "checks_unfinished", "had not finished at the merge"),
    )
    for wanted, outcome, words in outcomes:
        if names := sorted(name for name, bucket in judged.items() if bucket == wanted):
            return MergeReview(outcome, f"{words}: {'; '.join(names)}")
    if not policy.required_checks and (minimum := policy.min_checks):
        # Counted as the gate counts: a context that names a check, ignoring case, is that check.
        folded = {name.casefold() for name in check_names}
        total = len(check_names) + len({name.casefold() for name in found} - folded)
        if total < minimum:
            return MergeReview(
                "checks_unfinished", f"only {total} checks had reported (at least {minimum})"
            )
    if unresolved := unresolved_threads(threads):
        return MergeReview("threads_unresolved", f"{len(unresolved)} unresolved review threads")
    return MergeReview("passed", "every judged check had passed at the merge")


async def _review(
    uow: UnitOfWork,
    repository: str,
    number: int,
    policy: GatePolicy,
    *,
    statuses_as_read: bool = False,
) -> tuple[PullRequest, MergeReview] | None:
    pull = await uow.pull_request(repository, number)
    if pull is None or pull.state != "merged":
        return None
    return pull, review_merge(
        pull,
        await uow.github_resource(repository, CHECKS, pull.head_sha),
        await uow.github_resource(repository, COMMIT_STATUSES, pull.head_sha),
        await uow.github_resource(repository, THREADS, str(number)),
        policy,
        statuses_as_read=statuses_as_read,
    )


def pending_numbers(cursor: FetchCursor | None) -> frozenset[int]:
    """The pull requests whose merges wait to be judged."""
    return frozenset(entry["number"] for entry in _entries(cursor).values())


def _entries(cursor: FetchCursor | None) -> dict[str, dict[str, Any]]:
    if cursor is None or not cursor.watermark:
        return {}
    return cast("dict[str, dict[str, Any]]", json.loads(cursor.watermark))


async def _save(
    uow: UnitOfWork, repository: str, cursor: FetchCursor | None, held: dict[str, dict[str, Any]]
) -> None:
    generation = 1 if cursor is None else cursor.generation + 1
    value = json.dumps(held, sort_keys=True) if held else ""
    await uow.save_fetch_cursor(
        repository, PENDING_REVIEWS, FetchCursor(value, format_time(uow.now()), generation)
    )


async def queue_merge_review(
    uow: UnitOfWork, repository: str, key: str, context: dict[str, Any]
) -> None:
    cursor = await uow.fetch_cursor(repository, PENDING_REVIEWS)
    held = _entries(cursor)
    held[key] = {**context, "since": format_time(uow.now())}
    await _save(uow, repository, cursor, held)


async def review_pending_merges(uow: UnitOfWork, repository: str, policy: GatePolicy) -> None:
    """Judge each waiting merge whose evidence has arrived, or that has waited too long."""
    cursor = await uow.fetch_cursor(repository, PENDING_REVIEWS)
    held = _entries(cursor)
    settled: list[str] = []
    for key, entry in held.items():
        context = {name: value for name, value in entry.items() if name != "since"}
        found = await _review(uow, repository, entry["number"], policy)
        review = (
            MergeReview("unreadable", "the merged pull request is not projected")
            if found is None
            else found[1]
        )
        since = observation_time(entry["since"])
        if review.outcome == "unreadable" and (
            since is not None and uow.now() - since < REVIEW_DEADLINE
        ):
            continue
        fields = {name: context[name] for name in ("repository", "number", "head_sha", "merge_sha")}
        recorded = await uow.append(
            NewEvent(
                "core",
                MERGE_REVIEWED,
                key,
                {**fields, "outcome": review.outcome, "detail": review.detail},
            )
        )
        if recorded.created and review.outcome != "passed":
            await uow.raise_item(
                OUTSIDE_GATE_MERGE,
                key,
                "orchestrator",
                {**context, "checks": review.outcome, "detail": review.detail},
            )
        settled.append(key)
    if settled:
        for key in settled:
            del held[key]
        await _save(uow, repository, cursor, held)


async def _next_batch(uow: UnitOfWork, repository: str) -> list[str]:
    subjects = sorted(await uow.active_item_subjects(OUTSIDE_GATE_MERGE))
    if len(subjects) <= SWEEP_BATCH:
        return subjects
    cursor = await uow.fetch_cursor(repository, SWEEP_PLACE)
    after = "" if cursor is None else cursor.watermark
    later = [subject for subject in subjects if subject > after]
    batch = (later + [subject for subject in subjects if subject <= after])[:SWEEP_BATCH]
    generation = 1 if cursor is None else cursor.generation + 1
    await uow.save_fetch_cursor(
        repository, SWEEP_PLACE, FetchCursor(batch[-1], format_time(uow.now()), generation)
    )
    return batch


async def retire_clean_outside_merges(uow: UnitOfWork, repository: str, policy: GatePolicy) -> None:
    """Close the open items, such as an earlier version's, whose merge went past nothing.

    A tick judges the next ``SWEEP_BATCH`` of them, around and around: each costs several reads,
    and few have anything new to say.
    """
    for subject in await _next_batch(uow, repository):
        item = await uow.active_item(OUTSIDE_GATE_MERGE, subject)
        if item is None or item.context.get("repository") != repository:
            continue
        number = item.context.get("number")
        if type(number) is not int:
            continue
        # An item that has stood this long gets no new read: its statuses are as last read.
        found = await _review(uow, repository, number, policy, statuses_as_read=True)
        if (
            found is not None
            and found[0].head_sha == item.context.get("head_sha")
            and found[1].outcome == "passed"
        ):
            await uow.retire_item(OUTSIDE_GATE_MERGE, subject)
