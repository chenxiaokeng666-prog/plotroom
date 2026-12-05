"""A worker's read of the CI of the pull requests it owns.

A worker has to fix its own PR's CI, so it may read that PR's check runs and the failing jobs'
kept logs, and nothing else of the merge side. This module decides what "owns" means and reads
what the worker may see; the poller (``adapters/github/details.py``) keeps the logs it is
allowed to serve, and only for the PRs this module says some worker owns.

A worker owns a PR when its lane does, by the merge gate's rule (``owning_lane``: the lane's
branch or branch pattern, else the PR number the lane named). A PR on a branch no lane matches
is also the worker's when one of its changed paths (the confirmed file list at the current head)
matches a glob the worker's lane claims. A PR another lane owns, or a branch that two lanes
match, is nobody's by claim: a claim names the paths a lane plans to change, not the PR of a
lane that happens to touch them. ``owning_lanes`` is the one place that rule lives.

A scoped session of a shared worker (``lane_binding``) owns only what its bound lane does.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from plotroom.core.claims import Claim, PathGlob, compile_glob
from plotroom.core.events import LedgerError
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import (
    CHECKS,
    MAIN_CI,
    GitHubRecord,
    GitHubResource,
    checks_for_head,
)
from plotroom.core.lane_binding import session_scope
from plotroom.core.main_red import JOB_LOGS, MAX_JOBS
from plotroom.core.merge_flakes import FAILURES
from plotroom.core.merge_lane import lane_matches_branch, owning_lane
from plotroom.core.pull_overlaps import confirmed_paths

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

    from plotroom.core.lane_binding import SessionCheckout, SessionScope
    from plotroom.core.lanes import Lane
    from plotroom.core.unit_of_work import UnitOfWork
    from plotroom.ports.store import Transaction

WORKER_CI_REFUSAL = "a worker may read the CI of its own pull requests only"
PULL_HEAD_SHA = "pull_head_sha"  # the attribute that marks a kept log as a pull request's
# An Actions job's page: its check run's URL, which also names the workflow run.
_JOB_URL = re.compile(
    r"https://[^/?#]+/[^/?#]+/[^/?#]+/actions/runs/([0-9]{1,18})/job/([0-9]{1,18})"
)


def worker_slug(role: str) -> str:
    return role.removeprefix("worker:")


@dataclass(frozen=True)
class FailingJob:
    """A failed Actions job of a PR's current head: its check run, job id, run and check name."""

    pull: int
    head_sha: str
    check: int
    job: int
    run: int
    name: str


@dataclass(frozen=True)
class PullCi:
    """What ``pr_ci`` shows: the PR's head and the check runs recorded at it."""

    number: int
    head_sha: str
    state: str
    as_of: str | None
    complete: bool
    checks: tuple[dict[str, Any], ...] | None  # None when no usable check evidence is recorded

    def render(self) -> dict[str, Any]:
        return {
            "pr": self.number,
            "head_sha": self.head_sha,
            "state": self.state,
            "as_of": self.as_of,
            "complete": self.complete,
            "checks": None if self.checks is None else list(self.checks),
        }


@dataclass(frozen=True)
class OwnedJobLog:
    """A worker's read of one job log: whether it owns the job, and the log kept for it."""

    owned: bool
    kept: GitHubResource | None


def owning_lanes(
    pull: PullRequest,
    paths: Collection[str] | None,
    lanes: Iterable[Lane],
    claims: Iterable[Claim],
) -> frozenset[str]:
    """The lanes that own ``pull``: its lane, or else those whose claims reach it."""
    lanes = list(lanes)
    owner = owning_lane(pull, lanes)
    if owner is not None:
        return frozenset({owner.id})
    same_repository = pull.head_repository == pull.repository and bool(pull.branch)
    if (
        not same_repository
        or paths is None
        or any(lane_matches_branch(lane, pull.branch) or lane.pr == pull.number for lane in lanes)
    ):
        return frozenset()
    known = {lane.id for lane in lanes}
    matchers: dict[str, list[PathGlob]] = defaultdict(list)
    for claim in claims:
        if claim.lane in known:
            matchers[claim.lane].append(compile_glob(claim.glob))
    return frozenset(
        lane
        for lane, globs in matchers.items()
        if any(glob.matches(path) for glob in globs for path in paths)
    )


class OwnerIndex:
    """The active lanes and their claims, read once, to ask who owns each of many PRs."""

    def __init__(self, lanes: list[Lane], claims: list[Claim]) -> None:
        self._lanes = lanes
        self._claims = claims
        self._workers = {lane.id: lane.worker for lane in lanes}

    @classmethod
    async def load(cls, reader: Transaction | UnitOfWork) -> OwnerIndex:
        return cls(await reader.active_lanes(), await reader.lane_claims())

    async def owners(
        self, reader: Transaction | UnitOfWork, pull: PullRequest, only: str | None = None
    ) -> frozenset[str]:
        """Who owns ``pull``; with ``only``, whether that worker does (and no more is read)."""
        claims = [
            claim for claim in self._claims if only is None or self._workers.get(claim.lane) == only
        ]
        owned = await self._owning(reader, pull, claims)
        return frozenset(self._workers[lane] for lane in owned)

    async def lane_owns(
        self, reader: Transaction | UnitOfWork, pull: PullRequest, lane: str
    ) -> bool:
        """Whether this one lane owns ``pull``; another lane of its worker does not count."""
        claims = [claim for claim in self._claims if claim.lane == lane]
        return lane in await self._owning(reader, pull, claims)

    async def _owning(
        self, reader: Transaction | UnitOfWork, pull: PullRequest, claims: list[Claim]
    ) -> frozenset[str]:
        owned = owning_lanes(pull, None, self._lanes, claims)  # by lane: no file list needed
        if owned or not claims or pull.state != "open":
            return owned
        paths = await confirmed_paths(reader, pull)
        return owning_lanes(pull, paths, self._lanes, claims)


def _job_of(check: GitHubRecord, pull: PullRequest) -> tuple[int, int] | None:
    """The (job, run) ids of an Actions check run of ``pull``, or None.

    The ids come from the page URL the check's record keeps. The run must be positively the
    PR's: the check names the PR among its pull requests, as a push to main's check does not.
    """
    url = check.details.get("run_url")
    match = _JOB_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None or pull.number not in check.details.get("pull_numbers", ()):
        return None
    return int(match.group(2)), int(match.group(1))


def _failed(check: GitHubRecord) -> bool:
    fields = check.fields
    return fields.get("status") == "completed" and fields.get("conclusion") in FAILURES


def _latest(resource: GitHubResource, head_sha: str) -> list[GitHubRecord] | None:
    """The check runs at ``head_sha``, a rerun replacing the run it reruns but nothing else.

    Unlike the gate's own pick (``checks_for_head``), two same-named jobs of different workflow
    runs stay apart, so one cannot hide the other's failure. None when the evidence is unusable.
    """
    if checks_for_head(resource, head_sha) is None:
        return None
    latest: dict[tuple[str, int | None, int | None], GitHubRecord] = {}
    for check in resource.records:
        app = check.details.get("app_id")
        url = check.details.get("run_url")
        match = _JOB_URL.fullmatch(url) if isinstance(url, str) else None
        if type(app) is int and app > 0:
            key = (check.fields["name"], app, int(match.group(1)) if match else None)
        else:
            key = (check.fields["name"], None, check.fields["id"])
        prior = latest.get(key)
        if prior is None or check.fields["id"] > prior.fields["id"]:
            latest[key] = check
    return list(latest.values())


async def _head_checks(
    reader: Transaction | UnitOfWork, pull: PullRequest
) -> tuple[GitHubResource | None, list[GitHubRecord] | None]:
    resource = await reader.github_resource(pull.repository, CHECKS, pull.head_sha)
    if resource is None or not resource.complete:
        return resource, None
    return resource, _latest(resource, pull.head_sha)


def _refused(scope: SessionScope) -> LedgerError:
    """The same text whatever the session asked for, so it says nothing about what exists."""
    only = "" if scope.lane is None else ", so it may read that lane's pull requests only"
    return LedgerError("forbidden", f"{WORKER_CI_REFUSAL}: {scope.reason}{only}")


async def _scope(
    reader: Transaction | UnitOfWork,
    repository: str,
    worker: str,
    checkout: SessionCheckout | None,
    shared: Collection[str],
) -> SessionScope | None:
    """The scope of the worker session's reads; one scoped to no lane is refused at once."""
    scope = await session_scope(
        reader, f"worker:{worker}", checkout, shared=shared, repository=repository
    )
    if scope is None or scope.writes_only:
        return None
    if scope.lane is None:
        raise _refused(scope)
    return scope


async def _owns(
    index: OwnerIndex,
    reader: Transaction | UnitOfWork,
    pull: PullRequest,
    worker: str,
    scope: SessionScope | None,
) -> bool:
    if scope is None:
        return worker in await index.owners(reader, pull, worker)
    return scope.lane is not None and await index.lane_owns(reader, pull, scope.lane)


async def read_pull_ci(
    reader: Transaction | UnitOfWork,
    repository: str,
    worker: str | None,
    number: int,
    ignored: Collection[str],
    *,
    checkout: SessionCheckout | None = None,
    shared: Collection[str] = (),
) -> PullCi | None:
    """The PR's checks at its head, or None when it is missing or ``worker`` does not own it.

    ``worker`` None reads any PR (the clerk and orchestrator). Each check is its name, status and
    conclusion; a failed Actions job also has its ``job`` id, to read with ``ci_log``, and whether
    its log is ``log_kept``. A check the merge gate ignores is marked ``ignored``.
    """
    scope = None if worker is None else await _scope(reader, repository, worker, checkout, shared)
    pull = await reader.pull_request(repository, number)
    if worker is not None and (
        pull is None or not await _owns(await OwnerIndex.load(reader), reader, pull, worker, scope)
    ):
        if scope is not None:
            raise _refused(scope)
        return None
    if pull is None:
        return None
    resource, latest = await _head_checks(reader, pull)
    rows: list[dict[str, Any]] | None = None
    if latest is not None:
        jobs = {
            found.check: found
            for found in (
                await failing_jobs_of(reader, pull, ignored) if pull.state == "open" else ()
            )
        }
        rows = []
        for check in sorted(latest, key=lambda check: (check.fields["name"], check.fields["id"])):
            name = check.fields["name"]
            row: dict[str, Any] = {
                "name": name,
                "status": check.fields.get("status"),
                "conclusion": check.fields.get("conclusion"),
            }
            if name in ignored:
                row["ignored"] = True
            elif (found := jobs.get(check.fields["id"])) is not None:
                kept = await reader.github_resource(repository, JOB_LOGS, str(found.job))
                row["job"] = found.job
                row["log_kept"] = kept is not None and kept.attributes.get(PULL_HEAD_SHA) == (
                    pull.head_sha
                )
            rows.append(row)
    return PullCi(
        number,
        pull.head_sha,
        pull.state,
        None if resource is None else resource.as_of,
        resource is not None and resource.complete,
        None if rows is None else tuple(rows),
    )


async def _main_runs(reader: Transaction | UnitOfWork, repository: str) -> frozenset[int]:
    """The workflow runs of main's CI, whose jobs belong to the red-main report."""
    main = await reader.github_resource(repository, MAIN_CI, "")
    ids = (run.fields.get("id") for run in (main.records if main is not None else ()))
    return frozenset(identifier for identifier in ids if type(identifier) is int)


def _pull_job_checks(
    pull: PullRequest, checks: Iterable[GitHubRecord], main_runs: frozenset[int]
) -> Iterator[tuple[GitHubRecord, int, int]]:
    """The check, job and run for each Actions job confirmed to be this PR's."""
    for check in checks:
        found = _job_of(check, pull)
        if found is not None and found[1] not in main_runs:
            yield check, *found


def _failing_jobs(
    pull: PullRequest, checks: Iterable[tuple[GitHubRecord, int, int]], ignored: Collection[str]
) -> list[FailingJob]:
    jobs = [
        FailingJob(pull.number, pull.head_sha, check.fields["id"], job, run, check.fields["name"])
        for check, job, run in checks
        if _failed(check) and check.fields["name"] not in ignored
    ]
    return sorted(jobs, key=lambda job: job.check)[:MAX_JOBS]


async def failing_jobs_of(
    reader: Transaction | UnitOfWork, pull: PullRequest, ignored: Collection[str]
) -> list[FailingJob]:
    """The failed, required Actions jobs of the PR's current head, at most ``MAX_JOBS``."""
    _, latest = await _head_checks(reader, pull)
    if not latest:
        return []
    main_runs = await _main_runs(reader, pull.repository)
    return _failing_jobs(pull, _pull_job_checks(pull, latest, main_runs), ignored)


def _job_refusal(
    check: GitHubRecord, ignored: Collection[str], retention_reason: str
) -> LedgerError:
    if check.fields["name"] in ignored:
        return LedgerError("forbidden", "This check is ignored by ignore_checks.")
    conclusion = check.fields.get("conclusion")
    if check.fields.get("status") != "completed" or conclusion is None:
        return LedgerError(
            "forbidden",
            "Job completion has not been recorded yet. Try again after the next GitHub read.",
        )
    if not _failed(check):
        return LedgerError("forbidden", f"Job did not fail ({conclusion}).")
    return LedgerError("forbidden", retention_reason)


async def read_owned_job_log(
    reader: Transaction | UnitOfWork,
    repository: str,
    worker: str,
    job: int,
    ignored: Collection[str],
    *,
    checkout: SessionCheckout | None = None,
    shared: Collection[str] = (),
) -> OwnedJobLog:
    """The kept log of ``job`` when it is a failed job of the current head of a PR ``worker`` owns.

    A log counts only when it was kept for a pull request (it carries that PR's head), so a
    red-main job's log is never a worker's. A kept log names the head to look at; a job with no
    log yet is looked for among the open PRs the worker owns. A refusal explains the job's
    state only after a current check ties it to an owned PR.
    """
    scope = await _scope(reader, repository, worker, checkout, shared)
    kept = await reader.github_resource(repository, JOB_LOGS, str(job))
    head = None if kept is None else kept.attributes.get(PULL_HEAD_SHA)
    refusal: LedgerError | None = None
    if kept is None or isinstance(head, str):
        index = await OwnerIndex.load(reader)
        for pull in await reader.open_pulls(repository):
            if head is not None and pull.head_sha != head:
                continue
            if not await _owns(index, reader, pull, worker, scope):
                continue
            resource, latest = await _head_checks(reader, pull)
            if resource is None or not latest:
                continue
            main_runs = await _main_runs(reader, pull.repository)
            checks = list(_pull_job_checks(pull, latest, main_runs))
            if any(found.job == job for found in _failing_jobs(pull, checks, ignored)):
                if kept is None:
                    raise LedgerError(
                        "not_found",
                        "No log has been recorded for this job yet. If collection is still "
                        "pending, try again after the next GitHub read.",
                    )
                return OwnedJobLog(True, kept)
            matched = next((check for check, check_job, _ in checks if check_job == job), None)
            retention_reason = f"Only the first {MAX_JOBS} failed jobs of a PR are kept."
            if matched is None:
                matched = next(
                    (
                        check
                        for check, check_job, _ in _pull_job_checks(
                            pull, resource.records, main_runs
                        )
                        if check_job == job
                    ),
                    None,
                )
                retention_reason = "The recorded job was not selected for log retention."
            if matched is not None:
                refusal = _job_refusal(matched, ignored, retention_reason)
    if refusal is not None:
        raise refusal
    if scope is not None:
        raise _refused(scope)
    return OwnedJobLog(False, None)


async def owned_failing_jobs(
    reader: Transaction | UnitOfWork, repository: str, ignored: Collection[str]
) -> list[FailingJob]:
    """The failed jobs of every open PR some worker owns whose log is not kept yet, once each.

    This is what the poller downloads, so it is the whole of what Plotroom spends GitHub requests
    on for pull request logs: a PR no worker owns gives nothing here. Two PRs on one head give a
    job once.
    """
    index = await OwnerIndex.load(reader)
    wanted: dict[int, FailingJob] = {}
    for pull in await reader.open_pulls(repository):
        if not await index.owners(reader, pull):
            continue
        for found in await failing_jobs_of(reader, pull, ignored):
            if (
                found.job not in wanted
                and await reader.github_resource(repository, JOB_LOGS, str(found.job)) is None
            ):
                wanted[found.job] = found
    return list(wanted.values())
