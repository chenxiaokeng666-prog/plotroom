"""Poll GitHub's read projections on the project's existing GitHub cadence."""

import asyncio
import logging
import traceback
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Any

import httpx

from plotroom.adapters.github import (
    GitHubCredential,
    GitHubHTTPError,
    GitHubRateLimited,
    GitHubRefused,
    GitHubServerError,
    GitHubUnavailable,
    parse_pull,
    repository_client,
    wake,
)
from plotroom.adapters.github.budget import hold_until, merge_verdict_live
from plotroom.adapters.github.ci import (
    JUnitBudget,
    fetch_checks,
    fetch_comparison,
    fetch_default_branch_head,
    fetch_main,
    fetch_main_ci,
)
from plotroom.adapters.github.commit_statuses import fetch_commit_statuses
from plotroom.adapters.github.deployments import poll_deployment, poll_deployments
from plotroom.adapters.github.head_merge import only_merges_default_branch
from plotroom.adapters.github.issue_details import (
    IssueRelationshipReadError,
    fetch_comment_backfill,
    fetch_comments,
    fetch_issue_comments,
    fetch_issue_tree,
    fetch_issues,
)
from plotroom.adapters.github.job_logs import fetch_job_log
from plotroom.adapters.github.junit import JUnitCache
from plotroom.adapters.github.kodus_review import fetch_kodus_review
from plotroom.adapters.github.pr_details import (
    fetch_files,
    fetch_labels,
    fetch_pull_text,
    fetch_threads,
)
from plotroom.adapters.github.pull_comparison import fetch_pull_comparison
from plotroom.adapters.github.read import (
    GitHubReadClient,
    GitHubReplyError,
    GitHubShapeError,
    obj,
    string,
)
from plotroom.adapters.github.wake import ForcedReadStopped, WakeTarget
from plotroom.core.events import format_time
from plotroom.core.github import (
    DETAILS,
    JUNIT_RELEASED,
    JUNIT_WAIT,
    JUNIT_WAIT_ENDED,
    MAX_UNREAD_HEAD_ATTEMPTS,
    PULL_DETAIL_ATTEMPT_PREFIX,
    PULL_REQUESTS,
    REVIEW_WAIT,
    UNREAD_HEAD_NEXT,
    UNREAD_HEAD_PREFIX,
    FetchCursor,
    FetchRetry,
    ObservedPull,
    PullRequest,
    apply_ask_comment_history,
    apply_comments,
    apply_merge_sha_backfill,
    valid_git_sha,
)
from plotroom.core.github_projection import (
    ASK_COMMENT_HISTORY,
    CHECKS,
    COMMENT_BACKFILL,
    COMMENTS,
    COMMIT_STATUSES,
    FAILING,
    FILES,
    ISSUE_PAGINATION_VERIFIED,
    ISSUE_RELATION_RETRY,
    ISSUE_TREE,
    ISSUES,
    KODUS_REVIEW,
    LABELS,
    MAIN,
    MAIN_CI,
    MAIN_CI_WINDOW,
    PULL_TEXT,
    REFUSED,
    THREADS,
    UNREADABLE,
    GitHubRecord,
    GitHubResource,
    apply_resource,
    ask_history_version,
    main_verdict,
    recorded_failure,
    recorded_unreadable,
)
from plotroom.core.ledger import Ledger
from plotroom.core.main_red import (
    JOB_LOGS,
    MAX_JOBS,
    decide_main,
    failing_jobs,
    report_red_main,
)
from plotroom.core.merge_flakes import (
    FLAKE_COMPARISONS,
    JUNIT_OPEN_STATES,
    MainPair,
    main_pairs,
    main_recovery_check_ids,
    main_runs,
    record_main_flakes,
    record_pull_flakes,
    record_same_head,
)
from plotroom.core.merge_gate import GateSnapshot
from plotroom.core.merge_overlap import PULL_COMPARISON, bind_overlap_labels
from plotroom.core.outside_merge import PENDING_REVIEWS, pending_numbers
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.core.worker_ci import PULL_HEAD_SHA, owned_failing_jobs
from plotroom.ports.clock import Clock

log = logging.getLogger("plotroom.github")
MAX_JUNIT_WAITS = 30
# A held pass, and the sweep of unread heads, start no further head once they made this many.
MAX_HELD_REQUESTS = 100
MAX_NEW_COMPARISONS = 4
MAX_ASK_HISTORIES = 4
MAX_MERGE_SHA_READS = 10  # per poll: 600 an hour at the default 60-second poll
MAX_LOG_ATTEMPTS = 3  # reads of one failing job's log per daemon run
KODUS_REVIEW_READ_TIMEOUT = 5.0
MERGE_SHA_READ_TIMEOUT = 3
MIN_MERGE_SHA_READ = 0.2
PULL_HEAD_CACHE_SECONDS = 10
PULL_HEAD_READ_TIMEOUT = 5
HEAD_MERGE_READ_TIMEOUT = 10  # about six reads; too short drops a good checklist
FAILING_REPORT_EVERY = timedelta(minutes=10)  # how often a read that keeps failing says so
_READ_ERRORS = (
    GitHubUnavailable,
    httpx.RequestError,
    KeyError,
    ValueError,
    TypeError,
    OverflowError,
)


_PACKAGE = Path(__file__).resolve().parents[2]  # the plotroom package


def _raised_at(exc: BaseException) -> str | None:
    """Where in Plotroom the error was raised, as ``file:line``; never what it said.

    The innermost Plotroom frame, so a library or built-in parse names the line that called it.
    A shared reply helper also names the line that called it, since many reads share it.
    """
    frames = [
        frame
        for frame in traceback.extract_tb(exc.__traceback__)
        if Path(frame.filename).resolve().is_relative_to(_PACKAGE)
    ]
    if not frames:
        return None
    raised = frames[-1]
    place = f"{Path(raised.filename).name}:{raised.lineno}"
    if Path(raised.filename).name == "read.py":
        callers = [frame for frame in frames[:-1] if frame.filename != raised.filename]
        if callers:
            place += f" from {Path(callers[-1].filename).name}:{callers[-1].lineno}"
    return place


def _cause(exc: Exception) -> dict[str, Any]:
    """What may be said of a failed read: its class and, for an HTTP read, status and URL path.

    Any other error also says where in Plotroom it was raised and, when it carries a fixed message
    of Plotroom's own, that message. Never other exception text, which for a transport or parse
    error can quote provider data.
    """
    status = endpoint = raised_at = said = None
    if isinstance(exc, GitHubHTTPError):
        status, endpoint = exc.status, exc.endpoint
    else:
        raised_at = _raised_at(exc)
        if isinstance(exc, httpx.RequestError):
            with suppress(RuntimeError):  # an error raised without its request
                endpoint = exc.request.url.path
        elif isinstance(exc, GitHubShapeError | GitHubReplyError):
            said = str(exc)
    return {
        "error": type(exc).__name__,
        "status": status,
        "endpoint": endpoint,
        "raised_at": raised_at,
        "said": said,
    }


def _described(cause: dict[str, Any]) -> str:
    parts = [f"error {cause['error']}"]
    if cause.get("said") is not None:
        parts[0] += f" ({cause['said']})"
    if cause["status"] is not None:
        parts.append(f"HTTP {cause['status']}")
    if cause["endpoint"] is not None:
        parts.append(f"endpoint {cause['endpoint']}")
    if cause.get("raised_at") is not None:
        parts.append(f"raised at {cause['raised_at']}")
    return ", ".join(parts)


def _failing_streak(
    previous: GitHubResource | None, cause: dict[str, Any], now: str
) -> dict[str, Any]:
    """The failure record of a row after another failed read: the streak keeps its start."""
    standing = recorded_failure(previous)
    since = standing["since"] if standing is not None else now
    return {"since": since, "last_seen": now, **cause}


async def _held_merged_mark(
    uow: UnitOfWork,
    pull: PullRequest,
    prior: FetchCursor | None,
    watermark: str,
    *,
    checks_only: bool = False,
) -> str:
    """The mark of a merged PR's detail read, withheld while something still waits for a read.

    A mark takes a merged PR out of the poll for good. So it is withheld while the merge waits to
    be judged, which ends within an hour, and while a JUnit read of its head is open, which gets
    a bounded number of passes: a mark stamped before then would leave a failed-then-passed check
    unseen.

    A ``checks_only`` read (the held pass) reads only the head's checks, so it never stamps: it
    releases the PR with ``JUNIT_RELEASED``, and a terminal slot reads it in full, after newer
    merges and closes, before stamping it. A PR that used up its passes is released with
    ``JUNIT_WAIT_ENDED`` instead, so that full read stamps it even while another PR on its head
    keeps the reads open. A full read that fails keeps either mark, and its place in line.
    """
    held = prior is not None and prior.watermark.startswith(JUNIT_WAIT)
    ended = prior is not None and prior.watermark == JUNIT_WAIT_ENDED
    released = prior is not None and prior.watermark == JUNIT_RELEASED
    if not watermark:
        return prior.watermark if prior is not None and (held or ended or released) else watermark
    if pull.number in pending_numbers(await uow.fetch_cursor(pull.repository, PENDING_REVIEWS)):
        return REVIEW_WAIT
    if ended:
        return watermark
    checks = await uow.github_resource(pull.repository, CHECKS, pull.head_sha)
    if checks is None or not any(
        row.details.get("junit_state") in JUNIT_OPEN_STATES for row in checks.records
    ):
        return JUNIT_RELEASED if checks_only else watermark
    used = int(prior.watermark.rsplit(":", 1)[1]) if prior is not None and held else 0
    if used < MAX_JUNIT_WAITS:
        return f"{JUNIT_WAIT}{used + 1}"
    await _leave_unread(uow, pull, checks)
    return JUNIT_WAIT_ENDED if checks_only else watermark


def _awaits_lookup(checks: GitHubResource) -> bool:
    """Whether a read of a head left a check waiting for the JUnit budget."""
    return any(
        row.details.get("junit_state") in ("deferred", "retry_deferred") for row in checks.records
    )


UNREAD_CAUSE = "not read: the merged PR left the poll after {passes} passes with this read open"
UNREAD_HEAD_CAUSE = "not read again: no pull request reads this head any longer"
# What makes a later read of a check wait or count its earlier tries.
_JUNIT_WAITING_KEYS = (
    "junit_deferred_polls",
    "junit_miss_remaining",
    "junit_unavailable_remaining",
)


def _end_open_reads(checks: GitHubResource, cause: str, *, final: bool) -> GitHubResource:
    """The head's checks with every open JUnit read, of the listed checks and of the failures
    kept from earlier reads, given ``unreadable`` with ``cause``.

    A ``final`` state is kept across later reads. One that is not leaves nothing to wait out, so
    a later read of the head looks the report up afresh.
    """

    def closed(details: dict[str, Any]) -> dict[str, Any]:
        if details.get("junit_state") not in JUNIT_OPEN_STATES:
            return details
        ended = {**details, "junit_state": "unreadable", "junit_failure": cause}
        if final:
            ended["junit_final"] = cause
        else:
            for key in _JUNIT_WAITING_KEYS:
                ended.pop(key, None)
        return ended

    history: dict[str, Any] = checks.attributes.get("prior_failures", {})
    attributes = dict(checks.attributes)
    if history:
        attributes["prior_failures"] = {
            key: {**row, "details": closed(row["details"])} for key, row in history.items()
        }
    records = tuple(replace(row, details=closed(row.details)) for row in checks.records)
    return replace(checks, records=records, attributes=attributes)


def _open_reads(checks: GitHubResource) -> list[str]:
    """The listed checks whose JUnit read is open."""
    return [
        row.key for row in checks.records if row.details.get("junit_state") in JUNIT_OPEN_STATES
    ]


def _open_kept(checks: GitHubResource) -> list[str]:
    """The checks whose JUnit read is open only among the failures kept from earlier reads."""
    listed = {row.key for row in checks.records}
    history: dict[str, Any] = checks.attributes.get("prior_failures", {})
    return [
        key
        for key, row in history.items()
        if key not in listed and row["details"].get("junit_state") in JUNIT_OPEN_STATES
    ]


def _open_passes(checks: GitHubResource | None) -> set[int]:
    """The passed checks whose stored JUnit read is open."""
    if checks is None:
        return set()
    return {
        row.fields["id"]
        for row in checks.records
        if row.fields.get("conclusion") == "success"
        and row.details.get("junit_state") in JUNIT_OPEN_STATES
    }


def _reads_its_head(pull: PullRequest, mark: FetchCursor | None) -> bool:
    """Whether a poll will read this PR's head again: it is open, or its detail read is not
    marked done (held, released, waiting, failed or not yet made)."""
    return (
        pull.state == "open"
        or mark is None
        or mark.watermark != f"{pull.updated_at}:{pull.version}"
    )


async def _record_unread_visit(
    uow: UnitOfWork, repository: str, sha: str, *, waiting: bool, spent: bool, now: str
) -> int | None:
    """Record the sweep's visit to an unread head, and close the head when it is done with.

    ``waiting`` says the visit failed or left a check waiting for a lookup, and ``spent`` that
    this costs one of the head's attempts. A head that waits and spent nothing is marked to be
    read first. A head with nothing waiting, or its last attempt spent, is closed unless a PR
    reads it again: return the checks closed, or None when it stays.
    """
    scope = f"{UNREAD_HEAD_PREFIX}{sha}"
    prior = await uow.fetch_cursor(repository, scope)
    used = (prior.generation - 1 if prior is not None else 0) + int(spent)
    if waiting and used < MAX_UNREAD_HEAD_ATTEMPTS:
        mark = "" if spent else UNREAD_HEAD_NEXT
        await uow.save_fetch_cursor(repository, scope, FetchCursor(mark, now, used + 1))
        return None
    for pull in await uow.pulls_at_heads(repository, (sha,)):
        mark = await uow.fetch_cursor(repository, f"{PULL_DETAIL_ATTEMPT_PREFIX}{pull.number}")
        if _reads_its_head(pull, mark):
            return None
    checks = await uow.github_resource(repository, CHECKS, sha)
    assert checks is not None  # the head was selected by its stored checks
    ended = _end_open_reads(checks, UNREAD_HEAD_CAUSE, final=False)
    if ended != checks:
        await uow.save_github_resource(repository, CHECKS, sha, ended)
    await uow.save_fetch_cursor(repository, scope, FetchCursor("", now, 1))  # attempts start over
    return len(_open_reads(checks)) + len(_open_kept(checks))


async def _leave_unread(uow: UnitOfWork, pull: PullRequest, checks: GitHubResource) -> None:
    """A merged PR leaves the poll with JUnit reads still open: give each such check a final
    state that proves nothing, with a cause that says it was not read, and say so once.

    A head that another PR still reads, open or merged and within its own passes, is left as
    it is: that PR's poll goes on reading it.
    """
    sharing: list[PullRequest] = []
    for other in await uow.pulls_at_heads(pull.repository, (pull.head_sha,)):
        if other.number == pull.number:
            continue
        mark = await uow.fetch_cursor(
            pull.repository, f"{PULL_DETAIL_ATTEMPT_PREFIX}{other.number}"
        )
        if other.state == "open" or (
            other.state == "merged" and (mark is None or mark.watermark.startswith(JUNIT_WAIT))
        ):
            sharing.append(other)

    unread = _open_reads(checks)
    log.warning(
        "Merged PR #%d left the poll after %d passes with %d checks unread on head %s%s",
        pull.number,
        MAX_JUNIT_WAITS,
        len(unread),
        pull.head_sha,
        "; another PR on that head goes on reading them" if sharing else "",
        extra={"pr": pull.number, "unread_checks": unread},
    )
    if sharing:
        return
    cause = UNREAD_CAUSE.format(passes=MAX_JUNIT_WAITS)
    await uow.save_github_resource(
        pull.repository, CHECKS, pull.head_sha, _end_open_reads(checks, cause, final=True)
    )


class _KodusReviewBudgetExhausted(Exception):
    """There is no time left to attempt another review read."""


async def _pull_revision_current(uow: UnitOfWork, pull: PullRequest) -> bool:
    current = await uow.pull_request(pull.repository, pull.number)
    return current is not None and (
        current.head_sha,
        current.version,
        current.updated_at,
        current.state,
        current.complete,
    ) == (pull.head_sha, pull.version, pull.updated_at, pull.state, pull.complete)


def _main_history(
    main: GitHubResource | None, main_ci: GitHubResource | None
) -> tuple[GitHubRecord, ...]:
    """The default branch's runs from both reads, newest first, each attempt once."""
    return tuple(
        sorted(
            {
                run.key: run
                for run in (*main_runs(main), *main_runs(main_ci, limit=MAIN_CI_WINDOW))
            }.values(),
            key=lambda run: (run.details["created_at"], run.fields["id"], run.fields["attempt"]),
            reverse=True,
        )
    )


class GitHubDetailPoller:
    def __init__(
        self,
        ledger: Ledger,
        clock: Clock,
        api: GitHubReadClient,
        credential: GitHubCredential,
        image_jobs: tuple[str, ...] = (),
        *,
        include_issue_tree: bool = False,
        ci_workflow: str | None = None,
        on_merge_evidence: Callable[[int], Awaitable[object]] | None = None,
    ) -> None:
        self.ledger = ledger
        self.clock = clock
        self.api = api
        self.credential = credential
        self.image_jobs = image_jobs
        self.include_issue_tree = include_issue_tree
        self.ci_workflow = ci_workflow
        self.on_merge_evidence = on_merge_evidence
        self._comparison_cursor = 0
        self._log_attempts: dict[int, int] = {}  # job id -> reads tried by this daemon
        self._ask_history_offset = 0
        # The HTTP status each resource was last refused with, so a standing refusal logs once.
        self._refused: set[tuple[str, int]] = set()
        self._refused_this_pass: set[tuple[str, int]] = set()
        # The cause each resource's unreadable result last had, so a standing cause logs once.
        # An entry goes only when that resource is read again and comes back clean (or fails).
        self._unreadable: dict[tuple[str, str], str] = {}
        # (resource, scope) -> (when its failing streak began, when that was last logged)
        self._failing_logged: dict[tuple[str, str], tuple[str, datetime]] = {}
        self._junit_offset = 0
        self._junit_cache = JUnitCache()  # what no later read can change, across polls
        # (PR, head asked about, open only) -> (when its last read began, that read)
        self._open_pull_reads: dict[
            tuple[int, str, bool], tuple[float, asyncio.Task[ObservedPull | None]]
        ] = {}
        # The heads a woken batch has read, and whether with their statuses: read each once.
        self._batch_heads: dict[str, bool] | None = None

    async def confirm_gate(self, snapshot: GateSnapshot) -> GateSnapshot | None:
        """Read authoritative evidence on demand for a pinned clerk recheck."""
        try:
            async with (
                asyncio.timeout(20),
                repository_client(self.credential) as client,
                self._counted("confirm_gate"),
            ):
                return await self.read_gate_snapshot(client, snapshot)
        except GitHubRateLimited as exc:
            await self.record_rate_limit(exc)
            return None
        except (
            GitHubUnavailable,
            httpx.RequestError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
            OverflowError,
        ):
            return None

    async def read_open_pull(self, number: int, given: str) -> ObservedPull | None:
        """An open PR as GitHub reports it right now; None when it cannot say.

        Reads are throttled per PR and given head, so a retry loop with one head does not hammer
        GitHub, while a newly pushed head always gets its own read. Inside the window a repeat
        gets None, which asserts nothing, rather than an answer that may no longer be current.
        Callers with the same head that arrive while a read is under way share it.
        """
        return await self._throttled_pull_read(number, given, open_only=True)

    async def read_pull(self, number: int, given: str) -> ObservedPull | None:
        """A PR in any state (open, closed or merged) as GitHub reports it right now; None when
        it cannot say. Throttled and shared as ``read_open_pull`` is, apart from it."""
        return await self._throttled_pull_read(number, given, open_only=False)

    async def _throttled_pull_read(
        self, number: int, given: str, *, open_only: bool
    ) -> ObservedPull | None:
        key = (number, given, open_only)
        seen = self._open_pull_reads.get(key)
        if seen is not None:
            started, task = seen
            if not task.done():
                return await asyncio.shield(task)
            if monotonic() - started < PULL_HEAD_CACHE_SECONDS:
                return None
        now = monotonic()
        self._open_pull_reads = {
            known: (began, read)
            for known, (began, read) in self._open_pull_reads.items()
            if not read.done() or now - began < PULL_HEAD_CACHE_SECONDS
        }
        task = asyncio.create_task(self._read_pull(number, open_only=open_only))
        self._open_pull_reads[key] = (now, task)
        return await asyncio.shield(task)

    async def _read_pull(self, number: int, *, open_only: bool) -> ObservedPull | None:
        try:
            async with (
                asyncio.timeout(PULL_HEAD_READ_TIMEOUT),
                repository_client(self.credential) as client,
                self._counted("read_pull_head"),
            ):
                if await self.cooling_down():  # an early answer is not worth the reserve
                    return None
                current = parse_pull(
                    await self.api.get(client, await self.credential.token(), f"/pulls/{number}")
                )
                if (
                    current.number != number
                    or (open_only and current.state != "open")
                    or not valid_git_sha(current.head_sha)
                ):
                    return None
                return current
        except GitHubRateLimited as exc:
            await self.record_rate_limit(exc)
            return None
        except (*_READ_ERRORS, TimeoutError):
            return None

    async def read_head_merge(self, before: str, after: str) -> bool:
        """Whether ``after`` only merges the default branch into ``before``; False if unknown."""
        try:
            async with (
                asyncio.timeout(HEAD_MERGE_READ_TIMEOUT),
                repository_client(self.credential) as client,
                self._counted("read_head_merge"),
            ):
                if await self.cooling_down():  # a checklist is not worth the reserve
                    return False
                return await only_merges_default_branch(
                    self.api, client, await self.credential.token(), before, after
                )
        except GitHubRateLimited as exc:
            await self.record_rate_limit(exc)
            return False
        except (*_READ_ERRORS, TimeoutError):
            return False

    async def read_gate_snapshot(
        self, client: httpx.AsyncClient, snapshot: GateSnapshot
    ) -> GateSnapshot | None:
        pull = snapshot.pull
        workflow = self.ci_workflow
        if pull is None or workflow is None or await self.cooling_down(essential=True):
            return None
        api, token = self.api, await self.credential.token()
        observed_at = format_time(self.clock.now())
        main_ci = await fetch_main_ci(
            api,
            client,
            token,
            workflow,
            snapshot.main_ci,
            None,
            tip_clock=self.clock if self.ledger.merge_gate_policy.wait_for_main_tip else None,
        )
        branch = main_ci.attributes["branch"]
        head = main_ci.attributes["head_sha"]
        checks = await fetch_checks(
            api,
            client,
            token,
            pull.head_sha,
            snapshot.checks,
            include_junit=False,
            kodus_review=self.ledger.merge_gate_policy.kodus_review,
        )
        try:
            statuses = await fetch_commit_statuses(api, client, token, pull.head_sha)
        except GitHubRateLimited:
            raise
        except GitHubRefused as exc:
            statuses = GitHubResource(
                (),
                complete=False,
                attributes={REFUSED: {"status": exc.status, "endpoint": exc.endpoint}},
            )
        except _READ_ERRORS:
            statuses = GitHubResource((), complete=False)
        labels = await fetch_labels(api, client, token, pull)
        threads = await fetch_threads(api, client, token, pull)
        text = await fetch_pull_text(api, client, token, pull)
        comparison = await fetch_pull_comparison(
            api,
            client,
            token,
            pull,
            branch,
            head,
            snapshot.comparison,
        )
        review = None
        if self.ledger.merge_gate_policy.kodus_review is not None:
            try:
                review = await self._read_kodus_review(client, token, pull)
            except GitHubRateLimited:
                raise
            except _READ_ERRORS:
                review = GitHubResource((), complete=False)
        current = obj(await api.get(client, token, f"/pulls/{pull.number}"))
        draft = current["draft"]
        identity = obj(current["head"])
        if (
            type(draft) is not bool
            or current["state"] != "open"
            or identity["sha"] != pull.head_sha
            or identity["ref"] != pull.branch
            or string(obj(identity["repo"])["full_name"]).lower() != pull.head_repository
            or format_time(datetime.fromisoformat(string(current["updated_at"]))) != pull.updated_at
        ):
            return None
        main_checked_at = format_time(self.clock.now())
        if await fetch_default_branch_head(api, client, token) != (branch, head):
            return None
        main = GitHubResource(
            (),
            attributes={"branch": branch, "head_sha": head},
            as_of=main_checked_at,
        )
        return replace(
            snapshot,
            pull=replace(pull, draft=draft, as_of=observed_at),
            pull_cursor=None,
            checks=replace(checks, as_of=observed_at),
            commit_statuses=replace(
                statuses,
                attributes={**statuses.attributes, "checks_generation": checks.generation},
                as_of=observed_at,
            ),
            main_ci=replace(main_ci, as_of=main_ci.as_of or observed_at),
            main=main,
            threads=replace(threads, as_of=observed_at),
            labels=replace(bind_overlap_labels(labels, snapshot.labels, pull), as_of=observed_at),
            pull_text=replace(text, as_of=observed_at),
            comparison=replace(comparison, as_of=observed_at),
            kodus_review=replace(review, as_of=observed_at) if review is not None else None,
        )

    @asynccontextmanager
    async def _counted(self, caller: str) -> AsyncGenerator[None]:
        """Count the requests of an on-demand read as ``caller``'s in the spend log."""
        if self.api.budget is None:
            yield
            return
        with self.api.budget.calling(caller):
            yield

    async def cooling_down(self, *, essential: bool = False) -> bool:
        """Whether a cooldown is running. An essential read (one that keeps a merge verdict
        fresh or confirms it, or reads the ticket tree) ignores the hold under the rate-limit
        floor, but stops with the reserve; a real limit stops every read."""
        repository = self.api.repository
        retry = await self.ledger.fetch_retry(repository, DETAILS)
        pr_retry = await self.ledger.fetch_retry(repository, PULL_REQUESTS)
        now = self.clock.now()
        if any(row and datetime.fromisoformat(row.until) > now for row in (retry, pr_retry)):
            return True
        budget = self.api.budget
        if essential:
            return budget is not None and not budget.reserve_ok()
        held = await hold_until(self.ledger, repository, now, budget)
        return held is not None or (budget is not None and budget.holding())

    async def record_rate_limit(self, exc: GitHubRateLimited) -> None:
        await self.ledger.set_github_error("GitHub rate limit reached")
        repository = self.api.repository
        retry = await self.ledger.fetch_retry(repository, DETAILS)
        backoff = retry.next_backoff if retry else 60
        until = format_time(exc.retry_at(self.clock.now(), backoff))
        next_retry = FetchRetry(max(until, retry.until) if retry else until, min(backoff * 2, 900))
        await self.ledger.run(
            "system", lambda uow: uow.save_fetch_retry(repository, DETAILS, next_retry)
        )
        if self.api.budget is not None:
            self.api.budget.note_cooldown(datetime.fromisoformat(next_retry.until))

    async def poll(self, client: httpx.AsyncClient, *, forced: bool = False) -> None:
        """One pass over every resource. A ``forced`` pass (woken by a webhook) leaves the
        scheduled pass's rotations alone: the JUnit offset, the held merged PRs, the sweep of
        unread heads and the forgetting of refusals."""
        repository = self.api.repository
        if await self.cooling_down(essential=not forced):
            return
        budget = self.api.budget
        held = await hold_until(self.ledger, repository, self.clock.now(), budget) is not None or (
            budget is not None and budget.holding()
        )
        optional = not held and (budget is None or budget.optional_ok())
        # Under the floor only the pull requests with an open merge verdict are kept fresh, and
        # only while the reserve lasts; between the floor and twice the floor Kodus is read for
        # those alone and the reads nothing needs right now wait.
        live: frozenset[str] | None = None
        if held or not optional:
            live = await merge_verdict_live(self.ledger)
            if held and (not live or (budget is not None and not budget.reserve_ok())):
                return
        retry = await self.ledger.fetch_retry(repository, DETAILS)
        try:
            token = await self.credential.token()
            self._refused_this_pass = set()
            # ``forced`` is passed only when set, so the scheduled call keeps its plain shape.
            if live is None and not held:
                if forced:
                    await self._poll_resources(client, token, forced=True)
                else:
                    await self._poll_resources(client, token)
                if not forced:
                    # Forget a refusal only once a whole scheduled pass finishes without it.
                    self._refused &= self._refused_this_pass
            else:
                # A reduced pass skips reads, and the refusals they would have repeated stay known.
                if forced:
                    await self._poll_resources(
                        client, token, live=live, gate_only=held, forced=True
                    )
                else:
                    await self._poll_resources(client, token, live=live, gate_only=held)
            # The pass moved the count: the optional phases go by the balance it left.
            optional = optional and (budget is None or budget.optional_ok())
            # A forced pass leaves the optional history reads (merge records, kept job logs) to the
            # scheduled one: a stop there would spend a read attempt and read nothing.
            if optional and not forced:
                await self._backfill_merge_shas(client, token)
            if not held:
                # Both log passes share a fraction of the evidence window.
                deadline = monotonic() + self.ledger.merge_gate_policy.max_age.total_seconds() / 4
                await self._report_red_main(
                    client, token, deadline, read_logs=optional and not forced
                )
                if optional and not forced:
                    await self._keep_owned_pull_logs(client, token, deadline)
        except GitHubRateLimited as exc:
            await self.record_rate_limit(exc)
        except GitHubUnavailable:
            # The PR poller exposes credential availability in the project snapshot.
            return
        else:
            if retry is not None and await self.ledger.fetch_retry(repository, DETAILS) == retry:
                await self.ledger.run(
                    "system", lambda uow: uow.save_fetch_retry(repository, DETAILS, None)
                )

    async def _report_red_main(
        self, client: httpx.AsyncClient, token: str, deadline: float, *, read_logs: bool = True
    ) -> None:
        """Keep the logs of a red main run's failing jobs and open (or clear) its one item."""
        repository = self.api.repository
        policy = self.ledger.merge_gate_policy
        if self.ci_workflow is None:
            return
        main_ci = await self.ledger.github_resource(repository, MAIN_CI)
        verdict, flakes = await self.ledger.run(
            "system", lambda uow: decide_main(uow, repository, main_ci, policy)
        )
        run = verdict.run if verdict.kind == "red" else None
        logs: dict[int, dict[str, Any]] = {}
        rate_limit: GitHubRateLimited | None = None
        checks = None
        jobs = failing_jobs(run, flakes) if run is not None else None
        if run is not None and jobs:
            checks = await self.ledger.github_resource(repository, CHECKS, run.fields["head_sha"])
            for job in jobs[:MAX_JOBS]:
                kept = await self.ledger.github_resource(repository, JOB_LOGS, str(job["id"]))
                if (
                    kept is None
                    and read_logs
                    and self._log_attempts.get(job["id"], 0) < MAX_LOG_ATTEMPTS
                ):
                    try:
                        kept = await self._read_job_log(
                            client,
                            token,
                            job["id"],
                            deadline,
                            {"run": f"{run.fields['id']}/{run.fields['attempt']}"},
                        )
                    except GitHubRateLimited as exc:
                        rate_limit = exc  # report what is known now; the cooldown covers the rest
                        break
                if kept is not None:
                    logs[job["id"]] = kept.attributes
        await self.ledger.run(
            "system",
            lambda uow: report_red_main(uow, repository, main_ci, policy, checks, logs),
        )
        if rate_limit is not None:
            raise rate_limit

    async def _keep_owned_pull_logs(
        self, client: httpx.AsyncClient, token: str, deadline: float
    ) -> None:
        """Keep the logs of the failed jobs of the open PRs a worker owns, as red main's are.

        Only a PR some worker owns is looked at (``owned_failing_jobs``), so a PR no worker owns
        costs no request. A job is read once, within what is left of the evidence window, and a
        log already kept is not read again.
        """
        repository = self.api.repository
        ignored = self.ledger.merge_gate_policy.ignore_checks
        wanted = await self.ledger.run(
            "system", lambda uow: owned_failing_jobs(uow, repository, ignored)
        )
        for target in wanted:
            if self._log_attempts.get(target.job, 0) >= MAX_LOG_ATTEMPTS:
                continue
            await self._read_job_log(
                client,
                token,
                target.job,
                deadline,
                {"run": str(target.run), PULL_HEAD_SHA: target.head_sha},
            )

    async def _read_job_log(
        self,
        client: httpx.AsyncClient,
        token: str,
        job: int,
        deadline: float,
        attributes: dict[str, Any],
    ) -> GitHubResource | None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None  # out of time this poll; the next poll tries again
        self._log_attempts[job] = self._log_attempts.get(job, 0) + 1
        try:
            async with asyncio.timeout(remaining):
                text = await fetch_job_log(self.api, client, token, job)
        except GitHubRateLimited:
            raise
        except (
            GitHubUnavailable,
            httpx.RequestError,
            httpx.InvalidURL,
            TimeoutError,
            KeyError,
            TypeError,
            ValueError,
        ):
            return None  # the item still opens; a later poll retries the log
        kept = GitHubResource((), attributes={**text, **attributes})
        repository = self.api.repository
        await self.ledger.run(
            "system",
            lambda uow: uow.save_github_resource(repository, JOB_LOGS, str(job), kept),
        )
        return kept

    async def _backfill_merge_shas(self, client: httpx.AsyncClient, token: str) -> None:
        as_of = format_time(self.clock.now())
        # The reads share an eighth of the evidence window, so a long history cannot make the
        # next poll late; whatever the window leaves is read on the next poll.
        deadline = monotonic() + self.ledger.merge_gate_policy.max_age.total_seconds() / 8
        pending = await self.ledger.github_pending_merge_shas(
            self.api.repository, as_of, MAX_MERGE_SHA_READS
        )
        for pull in pending:
            remaining = deadline - monotonic()
            if remaining < MIN_MERGE_SHA_READ:
                break  # too little left for a read to finish, which would only count as a try
            timeout = min(MERGE_SHA_READ_TIMEOUT, remaining)
            record = None
            rate_limit = None
            conclusive = True  # False when the failure says nothing about this PR
            try:
                async with asyncio.timeout(timeout):
                    record = await self.api.pull_merge_record(client, token, pull)
            except GitHubRateLimited as exc:
                rate_limit = exc
                conclusive = False
            except GitHubRefused, GitHubServerError, httpx.RequestError, TimeoutError:
                conclusive = False  # credential, outage, network or deadline: attempt only
            except (*_READ_ERRORS, RecursionError):
                pass  # Optional evidence remains pending, with no provider payload in logs.
            exhausted = await self.ledger.run(
                "system",
                partial(
                    apply_merge_sha_backfill,
                    target=pull,
                    record=record,
                    as_of=as_of,
                    exhaust=conclusive,
                ),
            )
            if exhausted:
                log.warning(
                    "No %s for %s#%d after repeated attempts; not retrying until the PR changes",
                    "merge commit" if pull.merge_commit_sha is None else "merger",
                    self.api.repository,
                    pull.number,
                )
            if rate_limit is not None:
                raise rate_limit

    async def _poll_resources(
        self,
        client: httpx.AsyncClient,
        token: str,
        *,
        live: frozenset[str] | None = None,
        gate_only: bool = False,
        forced: bool = False,
    ) -> None:
        """Refresh the resources. ``live`` limits Kodus reads (and, with ``gate_only``, every
        pull request read) to the pull requests with an open merge verdict. A ``forced`` pass
        keeps the JUnit offset and skips the held and unread-head passes."""
        api = self.api
        wait_for_tip = self.ledger.merge_gate_policy.wait_for_main_tip
        tip_clock = self.clock if wait_for_tip else None
        previous_ci = (
            await self.ledger.github_resource(api.repository, MAIN_CI) if wait_for_tip else None
        )
        main = await self._refresh(
            MAIN,
            "",
            lambda previous: fetch_main(
                api,
                client,
                token,
                self.image_jobs,
                previous,
                tip_clock=tip_clock,
                previous_ci=previous_ci,
            ),
        )
        main_ci = None
        if (workflow := self.ci_workflow) is not None:
            ci_branch = main
            if ci_branch is None and wait_for_tip:
                ci_branch = await self.ledger.github_resource(api.repository, MAIN)
            main_ci = await self._refresh(
                MAIN_CI,
                "",
                lambda previous: fetch_main_ci(
                    api,
                    client,
                    token,
                    workflow,
                    previous,
                    ci_branch,
                    tip_clock=tip_clock,
                ),
            )
        issues = (
            None
            if gate_only
            else await self._refresh(
                ISSUES, "", lambda previous: fetch_issues(api, client, token, previous)
            )
        )
        if issues is not None:
            numbers = frozenset(
                row.fields["number"]
                for row in issues.records
                if row.kind in ("issue_opened", "issue_closed")
            )
            await self._poll_comments(client, token, numbers)
            await self._poll_ask_histories(client, token, issues)
        targets: dict[str, list[PullRequest]] = {}
        history = () if gate_only else _main_history(main, main_ci)
        if main is not None:
            targets[main.attributes["head_sha"]] = []
            verdict = main_verdict(main)
            if verdict is not None:
                targets[verdict.fields["head_sha"]] = []
        for run in history:
            targets.setdefault(run.fields["head_sha"], [])
        pulls = await self.ledger.github_pull_targets(api.repository)
        if gate_only and live is not None:
            # Straight from the verdicts, so the rotation's open-PR limit cannot leave one out.
            async def verdict_pulls(uow: UnitOfWork) -> tuple[PullRequest, ...]:
                found = [await uow.pull_request(api.repository, int(number)) for number in live]
                return tuple(pull for pull in found if pull is not None and pull.state == "open")

            pulls = await self.ledger.run("system", verdict_pulls)
        for pull in pulls:
            targets.setdefault(pull.head_sha, []).append(pull)
        checks: dict[str, GitHubResource] = {}
        status_heads = await self._status_heads(pulls)
        recoveries = main_recovery_check_ids(history)
        # The heads this poll read for an open PR, or failed to: a read with a lookup turn for it.
        read: dict[str, GitHubResource | None] = {}
        recorded: set[int] = set()  # the PRs whose attempt this poll recorded
        junit_budget = JUnitBudget()
        junit_start = self._junit_offset % max(1, len(targets))
        budget = api.budget
        stopped = False
        for index, (sha, candidates) in enumerate(targets.items()):
            if not gate_only and budget is not None and budget.holding():
                # The floor was crossed mid-pass (a start-up pass reads every open pull request).
                # The pull requests not reached record no attempt, so they come first next time.
                stopped = True
                break
            attempts_before = junit_budget.attempts_left
            try:
                result = await self._refresh(
                    CHECKS,
                    sha,
                    lambda previous, sha=sha, allow_lookup=index >= junit_start: fetch_checks(
                        api,
                        client,
                        token,
                        sha,
                        previous,
                        recovery_check_ids=recoveries.get(sha, ()),
                        junit_budget=junit_budget,
                        allow_junit_lookup=allow_lookup,
                        kodus_review=self.ledger.merge_gate_policy.kodus_review,
                        junit_cache=self._junit_cache,
                        now=self.clock.now(),
                    ),
                    pulls=tuple(pull.number for pull in candidates),
                    read_statuses=partial(fetch_commit_statuses, api, client, token, sha)
                    if sha in status_heads
                    else None,
                )
            except GitHubRateLimited:
                for pull in candidates:
                    await self._record_pull_attempt(pull, complete=False)
                raise
            if any(pull.state == "open" for pull in candidates):
                read[sha] = result
            recorded.update(pull.number for pull in candidates)
            if result is not None:
                checks[sha] = result
            if (
                not forced
                and junit_budget.exhausted
                and junit_budget.attempts_left != attempts_before
            ):
                self._junit_offset = index + 1
            # Finish this head's selected pulls before a later head can stop the pass.
            for pull in candidates:
                await self._poll_pull_details(
                    client,
                    token,
                    pull,
                    main,
                    result,
                    needs_statuses=pull.state == "open" and sha in status_heads,
                    gate_only=gate_only,
                )
        if junit_budget.cut_off or junit_budget.deferred:
            # One line a poll, however many checks wait.
            log.info(
                "JUnit lookups this poll: %d cut off by the poll's budget, %d left for a later "
                "poll",
                junit_budget.cut_off,
                junit_budget.deferred,
                extra={"cut_off": junit_budget.cut_off, "deferred": junit_budget.deferred},
            )
        if stopped:
            return
        if not junit_budget.exhausted and not forced:
            self._junit_offset = 0
        if not gate_only:
            await self._poll_main_flakes(client, token, history, checks)
        if self.on_merge_evidence is not None:
            for pull in pulls:
                await self.on_merge_evidence(pull.number)

        if gate_only:
            pass  # a hold reads only what a merge verdict needs
        elif self.include_issue_tree or await self.ledger.goals_use_blockers():
            if issues is not None:
                await self._refresh(
                    ISSUE_TREE,
                    "",
                    lambda previous: fetch_issue_tree(api, client, token, issues, previous),
                )
            else:
                await self._mark_incomplete(ISSUE_TREE, "")
        if live is None:
            await poll_deployments(self.ledger, api, client, token, format_time(self.clock.now()))
        if self.ledger.merge_gate_policy.kodus_review is not None:
            if live is not None:
                pulls = tuple(pull for pull in pulls if str(pull.number) in live)
            await self._poll_kodus_reviews(client, token, pulls)
        if live is None and not forced:
            # Last, as the work no verdict waits for: merged PRs held for an open JUnit read, then
            # heads no PR reads again.
            await self._drain_held_merges(client, token, read, recorded, recoveries)
            # Without main's reads, a head of main's could look unread. Every head they list is
            # left to them, whatever its run's status: a run that completes is read again.
            if main is not None and (self.ci_workflow is None or main_ci is not None):
                # A listed run still in progress makes its head one the poll will read again. A
                # completed run outside the read window may stay listed for good.
                pending = {
                    run.fields["head_sha"]
                    for resource in (main, main_ci)
                    if resource is not None
                    for run in resource.records
                    if run.fields["status"] != "completed"
                }
                await self._sweep_unread_heads(client, token, pending | targets.keys())

    async def _status_heads(self, pulls: Collection[PullRequest]) -> set[str]:
        """The heads among ``pulls`` whose commit statuses are read with their checks."""
        policy = self.ledger.merge_gate_policy
        minimum_checks = policy.min_checks
        status_heads = (
            {pull.head_sha for pull in pulls if pull.state == "open"}
            if minimum_checks is not None and minimum_checks > 0
            else set[str]()
        )
        # A merge waiting to be judged is judged by its commit statuses too, with or without a
        # minimum: without ``required_checks`` every context at the merge counts.
        waiting = pending_numbers(
            await self.ledger.fetch_cursor(self.api.repository, PENDING_REVIEWS)
        )
        status_heads |= {pull.head_sha for pull in pulls if pull.number in waiting}
        return status_heads

    async def _drain_held_merges(
        self,
        client: httpx.AsyncClient,
        token: str,
        read: dict[str, GitHubResource | None],
        recorded: set[int],
        recoveries: Mapping[str, set[int]],
    ) -> None:
        """Read the checks of the merged PRs held for an open JUnit read, on a budget of their own.

        Up to ``HELD_JUNIT_PULL_BUDGET`` held PRs are selected, least recently read first. A head
        is read only while the held budget has a lookup left and the pass has made fewer than
        ``MAX_HELD_REQUESTS`` requests, so every pass a PR spends had a turn; one not reached
        spends none and comes first next poll. A head this poll already read for an open PR
        (``read``) is not read again, which would unbind that PR's commit statuses from its
        checks: the held PR's attempt is recorded from that read, unless it left a check waiting
        for a lookup, which gave the PR no turn. A PR whose attempt this poll already recorded
        (``recorded``), as when its full read in a terminal slot first held it, is left alone: one
        read spends one pass. A visit reads the head's checks alone, with no JUnit cooldown, since
        the visits are rationed already.
        """
        api = self.api
        held = await self.ledger.github_held_pull_targets(api.repository)
        if not held:
            return
        junit_budget = JUnitBudget()
        budget = api.budget
        open_reads = frozenset(read)
        started = api.requests
        visited = shared = waiting = 0
        for pull in held:
            sha = pull.head_sha
            if pull.number in recorded:
                continue
            if sha in open_reads and (result := read[sha]) is not None and _awaits_lookup(result):
                waiting += 1
                continue  # the open PR's read had no turn for it: no pass spent
            if sha in read:
                shared += 1
            elif (
                junit_budget.exhausted
                or api.requests - started >= MAX_HELD_REQUESTS
                or (budget is not None and budget.holding())
            ):
                waiting += 1
                continue  # no read, no pass spent: the PR keeps its place in line
            else:
                visited += 1
                try:
                    read[sha] = await self._refresh(
                        CHECKS,
                        sha,
                        lambda previous, sha=sha: fetch_checks(
                            api,
                            client,
                            token,
                            sha,
                            previous,
                            recovery_check_ids=recoveries.get(sha, ()),
                            junit_budget=junit_budget,
                            kodus_review=self.ledger.merge_gate_policy.kodus_review,
                            junit_cache=self._junit_cache,
                            now=self.clock.now(),
                            junit_cooldowns=False,
                        ),
                        pulls=(pull.number,),
                    )
                except GitHubRateLimited:
                    await self._record_pull_attempt(pull, complete=False, checks_only=True)
                    raise
            result = read[sha]
            await self._record_pull_attempt(
                pull, result is not None and result.complete, checks_only=True
            )
        # One line a poll while merged PRs are held, however many there are.
        log.info(
            "Held merged PRs this poll: %d selected, %d heads read, %d on heads already read, "
            "%d left for a later poll; their JUnit lookups: %d cut off, %d deferred",
            len(held),
            visited,
            shared,
            waiting,
            junit_budget.cut_off,
            junit_budget.deferred,
            extra={
                "held": len(held),
                "visited": visited,
                "shared": shared,
                "waiting": waiting,
                "cut_off": junit_budget.cut_off,
                "deferred": junit_budget.deferred,
            },
        )

    async def _sweep_unread_heads(
        self, client: httpx.AsyncClient, token: str, targeted: Collection[str]
    ) -> None:
        """End the JUnit lookups of heads no pull request reads again, on a budget of their own.

        Up to ``UNREAD_JUNIT_HEAD_BUDGET`` heads with open lookups are selected, none of them
        ``targeted`` by this poll or held by a listed run still in progress. Each is read once
        more, with no JUnit cooldown and with its passed checks whose lookup is open looked up as
        recoveries, so the usual rules judge what its reports say. A read that leaves no check
        waiting for a lookup closes the head: whatever is still open gets ``unreadable``. A read
        that fails, or the sweep's first read when it leaves a check waiting, spends one of
        ``MAX_UNREAD_HEAD_ATTEMPTS``, the last of which closes the head too; a later read that
        leaves one waiting had only part of the budget, spends nothing and puts the head first in
        line. No head is started once the budget has no lookup left or the sweep has made
        ``MAX_HELD_REQUESTS`` requests.
        """
        api = self.api
        heads = await self.ledger.github_unread_junit_heads(api.repository, targeted)
        if not heads:
            return
        junit_budget = JUnitBudget()
        budget = api.budget
        started = api.requests
        visited = closed = unread = 0
        for sha in heads:
            if (
                junit_budget.exhausted
                or api.requests - started >= MAX_HELD_REQUESTS
                or (budget is not None and budget.holding())
            ):
                break
            first = visited == 0
            visited += 1
            result = await self._refresh(
                CHECKS,
                sha,
                lambda previous, sha=sha: fetch_checks(
                    api,
                    client,
                    token,
                    sha,
                    previous,
                    recovery_check_ids=_open_passes(previous),
                    junit_budget=junit_budget,
                    kodus_review=self.ledger.merge_gate_policy.kodus_review,
                    junit_cache=self._junit_cache,
                    now=self.clock.now(),
                    junit_cooldowns=False,
                ),
            )
            waiting = result is None or _awaits_lookup(result)
            ended = await self.ledger.run(
                "system",
                partial(
                    _record_unread_visit,
                    repository=api.repository,
                    sha=sha,
                    waiting=waiting,
                    spent=waiting and (result is None or first),
                    now=format_time(self.clock.now()),
                ),
            )
            if ended is not None:
                closed += 1
                unread += ended
        # One line a poll while heads are selected, however many there are.
        left = len(heads) - closed
        log.info(
            "Unread heads with open JUnit lookups this poll: %d selected, %d read, %d closed "
            "(%d checks unread), %d left for a later poll",
            len(heads),
            visited,
            closed,
            unread,
            left,
            extra={
                "selected": len(heads),
                "visited": visited,
                "closed": closed,
                "unread_checks": unread,
                "left": left,
            },
        )

    async def _poll_pull_details(
        self,
        client: httpx.AsyncClient,
        token: str,
        pull: PullRequest,
        main: GitHubResource | None,
        checks: GitHubResource | None,
        *,
        needs_statuses: bool,
        gate_only: bool = False,
    ) -> None:
        api = self.api
        complete = False
        try:
            observations: dict[str, GitHubResource | None] = {}
            for resource, read in (
                (THREADS, fetch_threads),
                (FILES, fetch_files),
                (LABELS, fetch_labels),
            ):
                if gate_only and resource == FILES:
                    continue  # the gate does not read the changed files
                observations[resource] = await self._refresh(
                    resource,
                    str(pull.number),
                    lambda _, read=read: read(api, client, token, pull),
                    pulls=(pull.number,),
                    pull=pull,
                )
            if self.ci_workflow is not None:
                if pull.state == "open":
                    observations[PULL_COMPARISON] = (
                        await self._refresh(
                            PULL_COMPARISON,
                            str(pull.number),
                            lambda previous: fetch_pull_comparison(
                                api,
                                client,
                                token,
                                pull,
                                main.attributes["branch"],
                                main.attributes["head_sha"],
                                previous,
                            ),
                            pull=pull,
                        )
                        if main is not None and main.complete
                        else None
                    )
                observations[PULL_TEXT] = await self._refresh(
                    PULL_TEXT,
                    str(pull.number),
                    lambda _: fetch_pull_text(api, client, token, pull),
                    pull=pull,
                )
            files = observations.get(FILES)
            if files is not None and checks is not None:
                await self.ledger.run(
                    "system",
                    partial(
                        record_pull_flakes,
                        repository=api.repository,
                        pull=pull,
                        checks=checks,
                        files=files,
                        ignored_checks=self.ledger.merge_gate_policy.ignore_checks,
                    ),
                )
            complete = (
                checks is not None
                and checks.complete
                and all(value is not None and value.complete for value in observations.values())
            )
        finally:
            await self._record_pull_attempt(pull, complete, needs_statuses=needs_statuses)

    async def _poll_kodus_reviews(
        self, client: httpx.AsyncClient, token: str, pulls: tuple[PullRequest, ...]
    ) -> None:
        deadline = monotonic() + min(
            KODUS_REVIEW_READ_TIMEOUT, self.ledger.merge_gate_policy.max_age.total_seconds() / 4
        )
        attempts: list[tuple[tuple[str, int, int], PullRequest]] = []
        for pull in pulls:
            if pull.state != "open":
                continue
            previous = await self.ledger.github_resource(
                self.api.repository, KODUS_REVIEW, str(pull.number)
            )
            last_attempt = previous.as_of if previous is not None else ""
            generation = previous.generation if previous is not None else 0
            attempts.append(((last_attempt, generation, pull.number), pull))
        # Ordinary PR targets rotate independently. Prioritize the least recently
        # attempted review within each batch so a slow PR cannot monopolize it.
        for _, pull in sorted(attempts, key=lambda target: target[0]):
            try:
                await self._refresh(
                    KODUS_REVIEW,
                    str(pull.number),
                    lambda _, pull=pull: self._read_kodus_review(
                        client, token, pull, deadline=deadline
                    ),
                    pull=pull,
                )
            except _KodusReviewBudgetExhausted:
                break

    async def _read_kodus_review(
        self,
        client: httpx.AsyncClient,
        token: str,
        pull: PullRequest,
        *,
        deadline: float | None = None,
    ) -> GitHubResource:
        policy = self.ledger.merge_gate_policy.kodus_review
        assert policy is not None
        timeout = KODUS_REVIEW_READ_TIMEOUT
        if deadline is not None:
            timeout = min(timeout, deadline - monotonic())
            if timeout <= 0:
                raise _KodusReviewBudgetExhausted
        try:
            async with asyncio.timeout(timeout):
                return await fetch_kodus_review(self.api, client, token, pull, policy)
        except TimeoutError, RecursionError:
            raise GitHubUnavailable("Kodus review read exceeded its limits") from None

    async def _poll_main_flakes(
        self,
        client: httpx.AsyncClient,
        token: str,
        history: tuple[GitHubRecord, ...],
        checks: dict[str, GitHubResource],
    ) -> None:
        api = self.api
        pairs = main_pairs(history, checks)
        distinct = {(pair.base, pair.head): pair for pair in pairs if pair.base != pair.head}
        observations: dict[str, GitHubResource | None] = {}
        pending: list[tuple[str, MainPair]] = []
        for pair in distinct.values():
            key = f"{pair.base}...{pair.head}"
            cached = await self.ledger.github_resource(api.repository, FLAKE_COMPARISONS, key)
            if cached is not None and cached.complete:
                observations[key] = cached
            else:
                pending.append((key, pair))
        if pending:
            offset = self._comparison_cursor % len(pending)
            for key, pair in (pending[offset:] + pending[:offset])[:MAX_NEW_COMPARISONS]:
                observations[key] = await self._refresh(
                    FLAKE_COMPARISONS,
                    key,
                    lambda _, pair=pair: fetch_comparison(api, client, token, pair.base, pair.head),
                )
            self._comparison_cursor = offset + MAX_NEW_COMPARISONS
        for pair in pairs:
            comparison = observations.get(f"{pair.base}...{pair.head}")
            await self.ledger.run(
                "system",
                partial(
                    record_main_flakes,
                    repository=api.repository,
                    pair=pair,
                    comparison=comparison,
                    record_same_head_candidate=False,
                ),
            )

    async def _record_pull_attempt(
        self,
        pull: PullRequest,
        complete: bool,
        *,
        needs_statuses: bool = False,
        checks_only: bool = False,
    ) -> None:
        """Record a PR's detail read. ``checks_only`` is a held merged PR's read of its head's
        checks alone: it can keep or release the hold, never stamp the PR (``_held_merged_mark``).
        """

        async def write(uow: UnitOfWork) -> None:
            if not await _pull_revision_current(uow, pull):
                return
            if complete and needs_statuses:
                checks = await uow.github_resource(pull.repository, CHECKS, pull.head_sha)
                statuses = await uow.github_resource(
                    pull.repository, COMMIT_STATUSES, pull.head_sha
                )
                statuses_complete = (
                    checks is not None
                    and checks.complete
                    and statuses is not None
                    and statuses.complete
                    and statuses.attributes.get("repository") == pull.repository
                    and statuses.attributes.get("head_sha") == pull.head_sha
                    and statuses.attributes.get("checks_generation") == checks.generation
                )
            else:
                statuses_complete = not needs_statuses
            scope = f"{PULL_DETAIL_ATTEMPT_PREFIX}{pull.number}"
            prior = await uow.fetch_cursor(pull.repository, scope)
            watermark = (
                f"{pull.updated_at}:{pull.version}" if complete and statuses_complete else ""
            )
            if pull.state == "merged":
                watermark = await _held_merged_mark(
                    uow, pull, prior, watermark, checks_only=checks_only
                )
            await uow.save_fetch_cursor(
                pull.repository,
                scope,
                FetchCursor(
                    watermark, format_time(self.clock.now()), prior.generation + 1 if prior else 1
                ),
            )

        await self.ledger.run("system", write)

    async def _poll_comments(
        self, client: httpx.AsyncClient, token: str, numbers: frozenset[int]
    ) -> None:
        repository = self.api.repository
        for resource, fetch in (
            (COMMENTS, fetch_comments),
            (COMMENT_BACKFILL, fetch_comment_backfill),
        ):
            baseline = await self.ledger.fetch_cursor(repository, resource)
            position = baseline.watermark if baseline else ""
            if position == "done":
                continue
            try:
                comments, watermark = await fetch(self.api, client, token, position, numbers)
            except GitHubRateLimited:
                raise
            except _READ_ERRORS as exc:
                cause = _cause(exc)
                log.warning(
                    "GitHub issue comment refresh failed: resource %s, %s",
                    resource,
                    _described(cause),
                    extra={"project": self.ledger.project_id, "resource": resource, **cause},
                )
                continue
            await self.ledger.run(
                "system",
                partial(
                    apply_comments,
                    repository=repository,
                    baseline=baseline,
                    comments=comments,
                    watermark=watermark,
                    as_of=format_time(self.clock.now()),
                    cursor_resource=resource,
                ),
            )

    async def _poll_ask_histories(
        self, client: httpx.AsyncClient, token: str, issues: GitHubResource
    ) -> None:
        if not issues.complete:
            return
        repository = self.api.repository
        pending = await self.ledger.pending_ask_issues(repository)
        targets: list[tuple[int, str, int]] = []
        for row in issues.records:
            if row.kind != "issue_closed" or (number := row.fields["number"]) not in pending:
                continue
            coverage = ask_history_version(row)
            if coverage is None:
                continue
            version, count = coverage
            prior = await self.ledger.github_resource(repository, ASK_COMMENT_HISTORY, str(number))
            if prior is None or prior.attributes.get("version") != version:
                targets.append((number, version, count))
        if not targets:
            return
        targets.sort()
        offset = self._ask_history_offset % len(targets)
        self._ask_history_offset = offset + MAX_ASK_HISTORIES
        for number, version, count in (targets[offset:] + targets[:offset])[:MAX_ASK_HISTORIES]:
            try:
                comments = await fetch_issue_comments(
                    self.api, client, token, number, version, count
                )
            except GitHubRateLimited:
                raise
            except _READ_ERRORS as exc:
                cause = _cause(exc)
                log.warning(
                    "GitHub ask comment history refresh failed: %s",
                    _described(cause),
                    extra={"project": self.ledger.project_id, "issue": number, **cause},
                )
                continue
            # Merge the records into the existing comment projection before marking this
            # particular issue version covered. The writer sees the facts and proof together.
            await self.ledger.run(
                "system",
                partial(
                    apply_ask_comment_history,
                    repository=repository,
                    number=number,
                    version=version,
                    comments=comments,
                    as_of=format_time(self.clock.now()),
                ),
            )

    async def _mark_incomplete(
        self,
        resource: str,
        scope: str,
        pulls: tuple[int, ...] = (),
        *,
        retry_issues: tuple[int, ...] = (),
        pull: PullRequest | None = None,
        refused: dict[str, Any] | None = None,
        failed: dict[str, Any] | None = None,
    ) -> str | None:
        """Mark the resource incomplete; a read that did not refuse drops any recorded refusal.

        ``failed`` is the cause of a read that failed: it extends the row's failing streak, and
        when that streak began is returned (None when nothing was written). A refusal ends the
        streak. Anything else, such as a rate limit, says nothing about it and leaves it.
        """

        async def write(uow: UnitOfWork) -> str | None:
            repository = self.api.repository
            if pull is not None and not await _pull_revision_current(uow, pull):
                return None
            attributes: dict[str, Any] = (
                {ISSUE_PAGINATION_VERIFIED: False} if resource == ISSUE_TREE else {}
            )
            previous = await uow.github_resource(repository, resource, scope)
            now = format_time(self.clock.now())
            if refused is not None:
                attributes[REFUSED] = refused
                if previous is not None and previous.attributes.get(FAILING) is not None:
                    attributes[FAILING] = None
            elif previous is not None and previous.attributes.get(REFUSED) is not None:
                attributes[REFUSED] = None
            if failed is not None:
                attributes[FAILING] = _failing_streak(previous, failed, now)
            if previous is not None and previous.attributes.get(UNREADABLE) is not None:
                attributes[UNREADABLE] = None
            if retry_issues:
                pending: set[int] = (
                    set(previous.attributes.get(ISSUE_RELATION_RETRY, [])) if previous else set()
                )
                attributes[ISSUE_RELATION_RETRY] = sorted(pending.union(retry_issues))
            await apply_resource(
                uow,
                repository,
                resource,
                scope,
                GitHubResource((), complete=False, attributes=attributes),
                now,
                pulls=pulls,
            )
            return attributes[FAILING]["since"] if failed is not None else None

        return await self.ledger.run("system", write)

    def _log_failure(
        self, resource: str, scope: str, cause: dict[str, Any], since: str | None
    ) -> None:
        """Say a read failed, and say it again at a bounded rate while the streak lasts."""
        key = (resource, scope)
        now = self.clock.now()
        since = since or format_time(now)  # no row was written: this failure stands alone
        logged = self._failing_logged.get(key)
        # A Kodus review that is only not ready reads the same way, and every open PR waits for
        # one: that is said once, as before. A transport or HTTP failure of it repeats.
        pending = resource == KODUS_REVIEW and cause["error"] == GitHubUnavailable.__name__
        if (
            logged is not None
            and logged[0] == since
            and (pending or now - logged[1] < FAILING_REPORT_EVERY)
        ):
            return
        self._failing_logged[key] = (since, now)
        log.warning(
            "GitHub projection refresh failed: resource %s, scope %s, %s, failing since %s",
            resource,
            scope or "-",
            _described(cause),
            since,
            extra={
                "project": self.ledger.project_id,
                "resource": resource,
                "scope": scope,
                "since": since,
                **cause,
            },
        )

    def _note_refusal(self, resource: str, status: int) -> bool:
        """Record the refusal and say whether it is new enough to log."""
        pair = (resource, status)
        self._refused_this_pass.add(pair)
        new = pair not in self._refused
        self._refused.add(pair)
        return new

    def _log_refusal(self, resource: str, exc: GitHubRefused) -> None:
        if self._note_refusal(resource, exc.status):
            log.warning(
                "GitHub refused a read: resource %s, endpoint %s, HTTP %s",
                resource,
                exc.endpoint,
                exc.status,
                extra={
                    "project": self.ledger.project_id,
                    "resource": resource,
                    "endpoint": exc.endpoint,
                    "status": exc.status,
                },
            )

    def _log_unreadable(self, resource: str, scope: str, cause: str) -> None:
        key = (resource, scope)
        if self._unreadable.get(key) != cause:
            log.warning(
                "GitHub comparison unreadable: resource %s, scope %s, cause %s",
                resource,
                scope,
                cause,
                extra={
                    "project": self.ledger.project_id,
                    "resource": resource,
                    "scope": scope,
                    "cause": cause,
                },
            )
        self._unreadable[key] = cause

    async def _refresh(
        self,
        resource: str,
        scope: str,
        read: Callable[[GitHubResource | None], Awaitable[GitHubResource]],
        *,
        pulls: tuple[int, ...] = (),
        pull: PullRequest | None = None,
        read_statuses: Callable[[], Awaitable[GitHubResource]] | None = None,
    ) -> GitHubResource | None:
        repository = self.api.repository
        previous = await self.ledger.github_resource(repository, resource, scope)
        started_at = format_time(self.clock.now()) if read_statuses is not None else None
        try:
            result = await read(previous)
        except IssueRelationshipReadError as exc:
            self._unreadable.pop((resource, scope), None)
            await self._mark_incomplete(resource, scope, pulls, retry_issues=exc.numbers)
            if isinstance(exc.cause, GitHubRateLimited):
                raise exc.cause from exc
            log.warning(
                "GitHub issue relationship refresh failed",
                extra={"project": self.ledger.project_id},
            )
            return None
        except GitHubRateLimited:
            self._unreadable.pop((resource, scope), None)
            await self._mark_incomplete(resource, scope, pulls, pull=pull)
            raise
        except GitHubRefused as exc:
            self._unreadable.pop((resource, scope), None)
            self._failing_logged.pop((resource, scope), None)
            self._log_refusal(resource, exc)
            # Rewrite a standing refusal too, so the row's as_of shows it is still observed.
            await self._mark_incomplete(
                resource,
                scope,
                pulls,
                pull=pull,
                refused={"status": exc.status, "endpoint": exc.endpoint},
            )
            return None
        except _READ_ERRORS as exc:
            self._unreadable.pop((resource, scope), None)
            cause = _cause(exc)
            # Every failing cycle stamps the row, so it shows the failure is still observed.
            since = await self._mark_incomplete(resource, scope, pulls, pull=pull, failed=cause)
            self._log_failure(resource, scope, cause, since)
            return None

        self._failing_logged.pop((resource, scope), None)
        if not result.complete and previous is not None:
            # An incomplete result merges into the row; a read that got through drops a stale
            # refusal or unreadable cause unless it carries its own.
            stale = {
                name: None
                for name in (REFUSED, UNREADABLE, FAILING)
                if name not in result.attributes and previous.attributes.get(name) is not None
            }
            if stale:
                result = replace(result, attributes={**result.attributes, **stale})
        cause = recorded_unreadable(result)
        if cause is None:
            self._unreadable.pop((resource, scope), None)

        statuses = None
        statuses_failure: dict[str, Any] | None = None
        if read_statuses is not None:
            try:
                statuses = await read_statuses()
            except GitHubRateLimited:
                await self._mark_incomplete(COMMIT_STATUSES, scope)
                raise
            except GitHubRefused as exc:
                self._log_refusal(COMMIT_STATUSES, exc)
                statuses = GitHubResource(
                    (),
                    complete=False,
                    attributes={REFUSED: {"status": exc.status, "endpoint": exc.endpoint}},
                )
            except _READ_ERRORS as exc:
                statuses_failure = _cause(exc)
                statuses = GitHubResource((), complete=False)
        statuses_since: str | None = None

        async def write(uow: UnitOfWork) -> bool:
            nonlocal statuses_since
            if (
                resource == ISSUE_TREE
                and await uow.github_resource(repository, resource, scope) != previous
            ):
                return False
            if pull is not None and not await _pull_revision_current(uow, pull):
                return False
            observed = result
            if resource == LABELS and pull is not None:
                previous_labels = await uow.github_resource(repository, LABELS, scope)
                observed = bind_overlap_labels(result, previous_labels, pull)
            as_of = started_at or observed.as_of or format_time(self.clock.now())
            await apply_resource(
                uow,
                repository,
                resource,
                scope,
                observed,
                as_of,
                pulls=pulls,
            )
            if statuses is not None:
                # Bind the two sources in the same transaction, including when
                # only the Check Runs read succeeded.
                checks = await uow.github_resource(repository, CHECKS, scope)
                assert checks is not None
                prior = await uow.github_resource(repository, COMMIT_STATUSES, scope)
                attributes = {**statuses.attributes, "checks_generation": checks.generation}
                if statuses_failure is not None:
                    streak = _failing_streak(prior, statuses_failure, as_of)
                    attributes[FAILING] = streak
                    statuses_since = streak["since"]
                    if prior is not None and prior.attributes.get(REFUSED) is not None:
                        attributes[REFUSED] = None
                elif not statuses.complete and recorded_failure(prior) is not None:
                    attributes[FAILING] = None
                await apply_resource(
                    uow,
                    repository,
                    COMMIT_STATUSES,
                    scope,
                    replace(statuses, attributes=attributes),
                    as_of,
                )
            if resource == CHECKS:
                await record_same_head(
                    uow,
                    repository,
                    result,
                    ignored_checks=self.ledger.merge_gate_policy.ignore_checks,
                )
            return True

        written = await self.ledger.run("system", write)
        if written and cause is not None:
            # Say it only once the row that carries the cause is written.
            self._log_unreadable(resource, scope, cause)
        if statuses_failure is not None:
            self._log_failure(COMMIT_STATUSES, scope, statuses_failure, statuses_since)
        elif statuses is not None:
            self._failing_logged.pop((COMMIT_STATUSES, scope), None)
        return result

    # --- reads woken by a webhook delivery ----------------------------------------------------

    async def forced_poll(
        self,
        client: httpx.AsyncClient,
        targets: Collection[WakeTarget],
        *,
        list_poll: Callable[[httpx.AsyncClient], Awaitable[object]] | None = None,
        on_start: Callable[[], None] | None = None,
    ) -> bool:
        """Read what a batch of webhook hints names, through the ordinary fetchers and writer.

        Nothing comes from a delivery: each target only selects which GitHub reads run. The
        caller runs this inside a ``ForcedAllowance``, which stops it before any request once it
        reaches its cap, the rate floor or the interval poll's deadline; a read cut off that way
        writes nothing for its resource. Returns whether the poll started (not cooling down).
        """
        if await self.cooling_down():  # never the reserve: that is for the merge gate
            return False
        self.ledger.set_github_webhook_poll(format_time(self.clock.now()))
        if on_start is not None:
            on_start()
        try:
            token = await self.credential.token()
            await self._forced_reads(client, token, targets, list_poll)
        except ForcedReadStopped as stop:
            log.info(
                "GitHub webhook poll stopped early: %s; the interval poll covers the rest",
                stop,
                extra={"project": self.ledger.project_id},
            )
        except GitHubRateLimited as exc:
            await self.record_rate_limit(exc)
        except GitHubUnavailable:
            pass  # the PR poller exposes credential availability in the project snapshot
        return True

    async def _forced_reads(
        self,
        client: httpx.AsyncClient,
        token: str,
        targets: Collection[WakeTarget],
        list_poll: Callable[[httpx.AsyncClient], Awaitable[object]] | None,
    ) -> None:
        self._batch_heads = {}
        try:
            await self._forced_batch(client, token, targets, list_poll)
        finally:
            self._batch_heads = None

    def _optional_reads(self) -> bool:
        """Whether reads nothing needs right now may run (above twice the floor)."""
        budget = self.api.budget
        return budget is None or budget.optional_ok()

    async def _forced_batch(
        self,
        client: httpx.AsyncClient,
        token: str,
        targets: Collection[WakeTarget],
        list_poll: Callable[[httpx.AsyncClient], Awaitable[object]] | None,
    ) -> None:
        by_kind: dict[str, list[str]] = {}
        for target in sorted(targets):
            by_kind.setdefault(target.kind, []).append(target.key)
        repository_wide = wake.REPOSITORY in by_kind
        if repository_wide:
            await self._forced_repository(client, list_poll)
        elif wake.MAIN in by_kind:
            await self._forced_main(client, token)
        for key in by_kind.get(wake.PULL, ()):
            await self._forced_pull(client, token, int(key))
        for key in by_kind.get(wake.REVIEWS, ()):
            if str(key) not in by_kind.get(wake.PULL, ()):
                await self._forced_threads(client, token, int(key))
        unknown_head = False
        for sha in sorted({*by_kind.get(wake.CHECKS, ()), *by_kind.get(wake.STATUS, ())}):
            if not await self._forced_checks(client, token, sha):
                unknown_head = True
        if wake.ISSUES in by_kind and not repository_wide:
            await self._forced_issues(client, token)
        for key in by_kind.get(wake.DEPLOYMENT, ()) if self._optional_reads() else ():
            await poll_deployment(
                self.ledger, self.api, client, token, int(key), format_time(self.clock.now())
            )
        if unknown_head and not repository_wide:
            # A SHA that is neither a projected PR head nor main's: the ordinary cycle decides.
            await self._forced_repository(client, list_poll)

    async def _forced_repository(
        self,
        client: httpx.AsyncClient,
        list_poll: Callable[[httpx.AsyncClient], Awaitable[object]] | None,
    ) -> None:
        if list_poll is not None:
            await list_poll(client)
        await self.poll(client, forced=True)

    async def _forced_main(self, client: httpx.AsyncClient, token: str) -> None:
        """The default branch's head and runs, its CI workflow, and the head's checks."""
        api = self.api
        wait_for_tip = self.ledger.merge_gate_policy.wait_for_main_tip
        tip_clock = self.clock if wait_for_tip else None
        previous_ci = (
            await self.ledger.github_resource(api.repository, MAIN_CI) if wait_for_tip else None
        )
        main = await self._refresh(
            MAIN,
            "",
            lambda previous: fetch_main(
                api,
                client,
                token,
                self.image_jobs,
                previous,
                tip_clock=tip_clock,
                previous_ci=previous_ci,
            ),
        )
        if (workflow := self.ci_workflow) is not None:
            ci_branch = main
            if ci_branch is None and wait_for_tip:
                ci_branch = await self.ledger.github_resource(api.repository, MAIN)
            await self._refresh(
                MAIN_CI,
                "",
                lambda previous: fetch_main_ci(
                    api, client, token, workflow, previous, ci_branch, tip_clock=tip_clock
                ),
            )
        if main is not None:
            await self._forced_checks(client, token, main.attributes["head_sha"])

    async def _forced_pull(self, client: httpx.AsyncClient, token: str, number: int) -> None:
        """Read one PR by number and project it without moving the list cursor, then read its
        head's checks and its detail resources as a scheduled pass would."""
        api = self.api
        try:
            observed = parse_pull(await api.get(client, token, f"/pulls/{number}"))
        except GitHubRateLimited:
            raise
        except _READ_ERRORS as exc:
            cause = _cause(exc)
            log.warning(
                "GitHub pull request read failed: %s",
                _described(cause),
                extra={"project": self.ledger.project_id, "pr": number, **cause},
            )
            return
        if observed.number != number or not valid_git_sha(observed.head_sha):
            return
        await self.ledger.commit_github_pull_read(
            api.repository, observed, format_time(self.clock.now())
        )
        pull = await self.ledger.pull_request(api.repository, number)
        if pull is None:
            return
        status_heads = await self._status_heads((pull,))
        # As a scheduled pass does: a merge waiting for its review has its statuses read with
        # its checks, while the per-PR detail read below stays for open PRs only.
        needs_statuses = pull.state == "open" and pull.head_sha in status_heads
        checks = await self._read_head_checks(
            client, token, pull.head_sha, (pull,), statuses=pull.head_sha in status_heads
        )
        main = await self.ledger.github_resource(api.repository, MAIN)
        await self._poll_pull_details(
            client, token, pull, main, checks, needs_statuses=needs_statuses
        )
        if self.ledger.merge_gate_policy.kodus_review is not None and (
            self._optional_reads() or str(number) in await merge_verdict_live(self.ledger)
        ):
            await self._poll_kodus_reviews(client, token, (pull,))

    async def _forced_threads(self, client: httpx.AsyncClient, token: str, number: int) -> None:
        """A projected PR's review threads, against its recorded head; else read the PR."""
        api = self.api
        pull = await self.ledger.pull_request(api.repository, number)
        if pull is None:
            await self._forced_pull(client, token, number)
            return
        await self._refresh(
            THREADS,
            str(number),
            lambda _: fetch_threads(api, client, token, pull),
            pulls=(number,),
            pull=pull,
        )

    async def _forced_checks(self, client: httpx.AsyncClient, token: str, sha: str) -> bool:
        """A projected head's checks, with its commit statuses where the scheduled pass reads
        them. False when the SHA heads no projected PR and is not main's head."""
        repository = self.api.repository
        pulls = await self.ledger.run("system", lambda uow: uow.pulls_at_heads(repository, (sha,)))
        main = await self.ledger.github_resource(repository, MAIN)
        if not pulls and (main is None or main.attributes.get("head_sha") != sha):
            return False
        await self._read_head_checks(
            client, token, sha, pulls, statuses=sha in await self._status_heads(pulls)
        )
        return True

    async def _read_head_checks(
        self,
        client: httpx.AsyncClient,
        token: str,
        sha: str,
        pulls: Collection[PullRequest],
        *,
        statuses: bool,
    ) -> GitHubResource | None:
        api = self.api
        repository = api.repository
        heads = self._batch_heads
        if heads is not None and sha in heads and (heads[sha] or not statuses):
            return await self.ledger.github_resource(repository, CHECKS, sha)  # read this batch
        if heads is not None:
            heads[sha] = heads.get(sha, False) or statuses
        main = await self.ledger.github_resource(repository, MAIN)
        main_ci = (
            await self.ledger.github_resource(repository, MAIN_CI)
            if self.ci_workflow is not None
            else None
        )
        recoveries = main_recovery_check_ids(_main_history(main, main_ci))
        return await self._refresh(
            CHECKS,
            sha,
            lambda previous: fetch_checks(
                api,
                client,
                token,
                sha,
                previous,
                recovery_check_ids=recoveries.get(sha, ()),
                junit_budget=JUnitBudget(),
                kodus_review=self.ledger.merge_gate_policy.kodus_review,
                junit_cache=self._junit_cache,
                now=self.clock.now(),
            ),
            pulls=tuple(pull.number for pull in pulls),
            read_statuses=partial(fetch_commit_statuses, api, client, token, sha)
            if statuses
            else None,
        )

    async def _forced_issues(self, client: httpx.AsyncClient, token: str) -> None:
        """The issue step: issues, their comments, ask histories and the issue tree."""
        api = self.api
        issues = await self._refresh(
            ISSUES, "", lambda previous: fetch_issues(api, client, token, previous)
        )
        if issues is not None:
            numbers = frozenset(
                row.fields["number"]
                for row in issues.records
                if row.kind in ("issue_opened", "issue_closed")
            )
            await self._poll_comments(client, token, numbers)
            await self._poll_ask_histories(client, token, issues)
        if self.include_issue_tree or await self.ledger.goals_use_blockers():
            if issues is not None:
                await self._refresh(
                    ISSUE_TREE,
                    "",
                    lambda previous: fetch_issue_tree(api, client, token, issues, previous),
                )
            else:
                await self._mark_incomplete(ISSUE_TREE, "")

    async def issue_tree(self) -> tuple[dict[str, Any], ...]:
        snapshot = await self.ledger.github_resource(self.api.repository, ISSUE_TREE)
        if snapshot is None or not snapshot.complete:
            raise ValueError("GitHub issue tree is incomplete")
        return tuple(row.details for row in snapshot.records)
