"""Read-only GitHub pull request intake."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable
from urllib.parse import urlsplit

import httpx

from plotroom._secret_file import read_secret_file
from plotroom.adapters.github.budget import (
    CYCLE,
    RateBudget,
    enter_hold,
    hold_until,
    merge_verdict_live,
)
from plotroom.adapters.github.wake import ForcedAllowance, WakeQueue, WakeTarget
from plotroom.core.events import format_time
from plotroom.core.github import (
    DETAILS,
    PULL_REQUESTS,
    FetchCursor,
    FetchRetry,
    ObservedPull,
    PullBackfill,
    valid_git_sha,
)
from plotroom.core.github_projection import MAIN, GitHubResource
from plotroom.core.ledger import Ledger
from plotroom.core.log_retention import sweep_job_logs
from plotroom.core.merge_gate import (
    FRESHNESS_INTERVALS,
    MAX_WINDOW,
    POLL_CYCLE,
    RECONCILE_EVERY,
    evidence_window,
)
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.ports.clock import Clock


class ForcedPoll(Protocol):
    """Read a batch of webhook targets (``GitHubDetailPoller.forced_poll``)."""

    async def __call__(
        self,
        client: httpx.AsyncClient,
        targets: Collection[WakeTarget],
        *,
        list_poll: Callable[[httpx.AsyncClient], Awaitable[object]] | None = None,
        on_start: Callable[[], None] | None = None,
    ) -> bool: ...


log = logging.getLogger("plotroom.github")
POLL_OVERLAP = timedelta(minutes=5)
PERIODS_KEPT = 5  # recent cycles the measured period is the longest of
WALK_GAPS_KEPT = 3  # recent gaps between full walks the measured span is the longest of
OVERRUN_REPORT_EVERY = timedelta(minutes=10)
REST_DIVISOR = 4  # a cycle always rests at least this fraction of the interval
GITHUB_API = "https://api.github.com"


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def _wait(event: asyncio.Event, seconds: float) -> None:
    """Wait until ``event`` is set or ``seconds`` pass (the rest between cycles with a queue)."""
    with suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await event.wait()


class GitHubUnavailable(Exception):
    """A provider error with a message safe to expose to the project."""


class GitHubHTTPError(GitHubUnavailable):
    """GitHub answered a read with an HTTP error. ``endpoint`` is the URL path, with no query."""

    def __init__(self, status: int, endpoint: str, message: str | None = None) -> None:
        super().__init__(message or f"GitHub read returned HTTP {status}")
        self.status = status
        self.endpoint = endpoint


class GitHubRefused(GitHubHTTPError):
    """GitHub answered 401 or 403 (not a rate limit) to a read."""


class GitHubServerError(GitHubHTTPError):
    """GitHub answered 5xx to a read: an outage, which says nothing about the resource."""


class GitHubRateLimited(GitHubUnavailable):
    def __init__(self, headers: httpx.Headers) -> None:
        super().__init__("GitHub rate limit reached")
        self._retry_after = headers.get("Retry-After")
        self._reset = (
            headers.get("X-RateLimit-Reset")
            if headers.get("X-RateLimit-Remaining") == "0"
            else None
        )

    def retry_at(self, now: datetime, fallback: int) -> datetime:
        if self._retry_after is not None:
            try:
                if self._retry_after.isdecimal():
                    return now + timedelta(seconds=max(1, int(self._retry_after)))
                parsed = parsedate_to_datetime(self._retry_after)
                return max(now + timedelta(seconds=1), parsed.replace(tzinfo=parsed.tzinfo or UTC))
            except ValueError, OverflowError:
                pass
        if self._reset is not None:
            try:
                return max(
                    now + timedelta(seconds=1), datetime.fromtimestamp(int(self._reset), tz=UTC)
                )
            except ValueError, OverflowError, OSError:
                pass
        return now + timedelta(seconds=fallback)


def is_rate_limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    if response.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in response.headers:
        return True
    try:
        payload: Any = response.json()
    except ValueError, UnicodeError, RecursionError:
        return False
    message = cast("dict[str, Any]", payload).get("message") if isinstance(payload, dict) else None
    return isinstance(message, str) and "rate limit" in message.lower()


def is_github_api_url(value: str) -> bool:
    if value == GITHUB_API:
        return True
    try:
        url = urlsplit(value)
        return (
            url.scheme == "http"
            and url.hostname in ("127.0.0.1", "::1")
            and url.port is not None
            and url.username is None
            and not (url.path or url.query or url.fragment)
            and value == f"http://{url.netloc}"
        )
    except ValueError:
        return False


class GitHubCredential(Protocol):
    """Supply the bearer for repository reads."""

    async def token(self) -> str: ...


@runtime_checkable
class _RejectableCredential(Protocol):
    async def reject(self, token: str) -> None: ...


def repository_client(
    credential: GitHubCredential, *, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    hooks: dict[str, list[Callable[[httpx.Response], Awaitable[None]]]] = {}
    if isinstance(credential, _RejectableCredential):
        rejecting = credential

        async def reject_unauthorized(response: httpx.Response) -> None:
            if response.status_code == 401:
                scheme, _, token = response.request.headers.get("Authorization", "").partition(" ")
                if scheme.casefold() == "bearer" and token:
                    await rejecting.reject(token)

        hooks["response"] = [reject_unauthorized]
    return httpx.AsyncClient(
        timeout=15, follow_redirects=False, trust_env=False, transport=transport, event_hooks=hooks
    )


def github_secret_name(project_id: str) -> str:
    return f"PLOTROOM_{project_id.upper().replace('-', '_')}_GITHUB_TOKEN"


class LocalGitHubCredential:
    def __init__(self, name: str, environment: Mapping[str, str], file: Path | None) -> None:
        self._name = name
        self._env = environment
        self._file = file

    async def token(self) -> str:
        candidate = self._env.get(self._name, "").strip()
        if not candidate and self._file is not None:
            try:
                candidate = await read_secret_file(self._file)
            except OSError, UnicodeError:
                raise GitHubUnavailable(
                    f"cannot read the configured GitHub token file ({self._name})"
                ) from None
        if not candidate:
            raise GitHubUnavailable(f"GitHub token missing ({self._name})")
        if (
            not candidate.isascii()
            or not candidate.isprintable()
            or any(c.isspace() for c in candidate)
        ):
            raise GitHubUnavailable(f"GitHub token is invalid ({self._name})")
        return candidate


def parse_pull(value: Any) -> ObservedPull:
    """One pull request as GitHub's list and single reads both return it."""
    if not isinstance(value, dict):
        raise ValueError("expected a pull request object")
    row = cast("dict[str, Any]", value)
    number, state, updated_at = row.get("number"), row.get("state"), row.get("updated_at")
    head: Any = row.get("head")
    body = row.get("body")
    if (
        type(number) is not int
        or not 0 < number <= 2**63 - 1
        or state not in ("open", "closed")
        or not isinstance(updated_at, str)
        or "merged_at" not in row
        or not isinstance(head, dict)
        or (body is not None and not isinstance(body, str))
    ):
        raise ValueError("incomplete pull request")
    fields = cast("dict[str, Any]", head)
    branch, sha = fields.get("ref"), fields.get("sha")
    if not isinstance(branch, str) or not branch or not isinstance(sha, str) or not sha:
        raise ValueError("incomplete pull request head")
    merged_at = row["merged_at"]
    if merged_at is not None and (state != "closed" or not isinstance(merged_at, str)):
        raise ValueError("invalid merged pull request")
    normalized = format_time(datetime.fromisoformat(updated_at))
    head_repo: Any = fields.get("repo")
    full_name: Any = (
        cast("dict[str, Any]", head_repo).get("full_name") if isinstance(head_repo, dict) else None
    )
    head_repository = full_name.lower() if isinstance(full_name, str) and full_name else None
    draft = row.get("draft")
    if draft is not None and type(draft) is not bool:
        raise ValueError("invalid pull request draft state")
    merge_sha = row.get("merge_commit_sha")
    if merged_at is not None and merge_sha is not None and not valid_git_sha(merge_sha):
        raise ValueError("invalid merge commit SHA")
    title = row.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError("invalid pull request title")
    return ObservedPull(
        number,
        branch,
        sha,
        head_repository,
        "merged" if merged_at is not None else state,
        normalized,
        body or "",
        draft,
        merge_sha if merged_at is not None else None,
        format_time(datetime.fromisoformat(merged_at)) if merged_at is not None else None,
        title,
    )


@dataclass(frozen=True)
class PullPage:
    """One page of the pull request list, newest-updated first."""

    pulls: tuple[ObservedPull, ...]
    number: int
    total: int | None  # from the ``last`` link; None when GitHub sent none
    final: bool  # nothing follows: the list ended, or the floor was reached
    crossed: bool  # a row older than the ``crossing`` mark was read


class PullRequestFetcher:
    """Fetch one resource. Pagination stays on the configured repository endpoint."""

    def __init__(self, api_url: str, repository: str, budget: RateBudget | None = None) -> None:
        self._endpoint = httpx.URL(f"{api_url}/repos/{repository}/pulls")
        self._budget = budget

    async def fetch(
        self, client: httpx.AsyncClient, token: str, floor: str | None
    ) -> tuple[ObservedPull, ...]:
        pulls: dict[int, ObservedPull] = {}
        async for page in self.pages(client, token, floor):
            for observed in page.pulls:
                previous = pulls.get(observed.number)
                if previous is None or previous.updated_at < observed.updated_at:
                    pulls[observed.number] = observed
        return tuple(pulls.values())

    async def pages(
        self,
        client: httpx.AsyncClient,
        token: str,
        floor: str | None,
        *,
        crossing: str | None = None,
    ) -> AsyncIterator[PullPage]:
        """Yield each page as it is read. Rows older than ``floor`` end the walk and are dropped;
        ``crossing`` only marks the first page that reaches rows older than it."""
        query = {"state": "all", "sort": "updated", "direction": "desc", "per_page": "100"}
        page = 1
        while True:
            if self._budget is not None:
                self._budget.admit()
            response = await client.get(
                self._endpoint,
                params={**query, "page": str(page)},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2026-03-10",
                },
            )
            if self._budget is not None:
                self._budget.observe(response)
            if is_rate_limited(response):
                raise GitHubRateLimited(response.headers)
            if response.status_code in (401, 403, 404):
                raise GitHubUnavailable("GitHub denied access to the configured repository")
            if response.status_code != 200:
                raise GitHubUnavailable(
                    f"GitHub pull request poll returned HTTP {response.status_code}"
                )
            pulls: dict[int, ObservedPull] = {}
            reached_floor = crossed = False
            try:
                rows: Any = response.json()
                if not isinstance(rows, list):
                    raise ValueError("expected a list of pull requests")
                for row in cast("list[Any]", rows):
                    observed = parse_pull(row)
                    if crossing is not None and observed.updated_at < crossing:
                        crossed = True
                    if floor is not None and observed.updated_at < floor:
                        reached_floor = True
                        continue
                    previous = pulls.get(observed.number)
                    if previous is None or previous.updated_at < observed.updated_at:
                        pulls[observed.number] = observed
            except ValueError, OverflowError:
                raise GitHubUnavailable(
                    "GitHub returned an invalid pull request response"
                ) from None
            link = response.links.get("next")
            final = link is None or reached_floor
            next_page = page + 1
            if not final:
                assert link is not None
                # GitHub can use its numeric repository route in Link. Only the page number
                # is needed, so every authenticated request stays on the configured endpoint.
                try:
                    next_page = int(httpx.URL(link["url"]).params["page"])
                except KeyError, ValueError, httpx.InvalidURL:
                    raise GitHubUnavailable(
                        "GitHub returned invalid pull request pagination"
                    ) from None
                if next_page != page + 1:
                    raise GitHubUnavailable("GitHub returned invalid pull request pagination")
            yield PullPage(
                tuple(pulls.values()), page, _page_of(response.links.get("last")), final, crossed
            )
            if final:
                return
            page = next_page


def _page_of(link: Mapping[str, str] | None) -> int | None:
    if link is None:
        return None
    try:
        total = int(httpx.URL(link["url"]).params["page"])
    except KeyError, ValueError, httpx.InvalidURL:
        return None
    return total if total > 0 else None


class GitHubPoller:
    def __init__(
        self,
        ledger: Ledger,
        clock: Clock,
        repo: str,
        credential: GitHubCredential,
        fetcher: PullRequestFetcher,
        seconds: int,
        budget: RateBudget | None = None,
        wake: WakeQueue | None = None,
    ) -> None:
        self._budget = budget
        self._wake = wake  # webhook hints, read between scheduled cycles
        self._optional_deferred = False  # whether the log said optional reads are being deferred
        self._ledger = ledger
        self._clock = clock
        self._repo = repo
        self._credential = credential
        self._fetcher = fetcher
        self._seconds = seconds
        self._retry_at: datetime | None = None
        self._marker_swept = False
        self._reconciled = False  # a full walk has finished since this process started
        self._periods: deque[float] = deque(maxlen=PERIODS_KEPT)  # recent seconds per cycle
        self._told_period: int | None = None  # the period the merge gate was last told
        self._marked = False  # whether the gate was told a cycle is in progress
        self._walked_at: datetime | None = None  # when the last full list walk finished
        self._walk_gaps: deque[float] = deque(maxlen=WALK_GAPS_KEPT)  # seconds between walks
        self._overruns = 0  # cycles past the window since the last report
        self._slowest = 0.0
        self._overrun_began: datetime | None = None
        self._reported: datetime | None = None

    async def poll(self, client: httpx.AsyncClient) -> bool:
        if not self._marker_swept:
            # A walk this instance did not run (a crash or cancel) left its progress marker.
            await self._ledger.clear_github_pull_backfill(self._repo)
            self._marker_swept = True
        retry = await self._ledger.fetch_retry(self._repo, PULL_REQUESTS)
        self._retry_at = await self._cooldown_until()
        if self._retry_at is not None and self._clock.now() < self._retry_at:
            await self._ledger.set_github_error("GitHub rate limit reached")
            return False
        held = await self._held_until()
        baseline = await self._ledger.fetch_cursor(self._repo, PULL_REQUESTS)
        cold = baseline is None or not baseline.watermark
        if held is not None and (cold or not await self._keeps_verdict_fresh()):
            # Under the floor: the board and the gate go on serving the last state, which the gate
            # refuses once it is older than its window. Not an error: GitHub is not unavailable.
            if self._ledger.waiting_for_github() and await self._ledger.fetch_cursor(
                self._repo, PULL_REQUESTS
            ):
                # A restart during a hold: the saved state is what the board and gate serve.
                await self._ledger.set_github_error(None)
            self._retry_at = held
            return False
        # Inclusive overlap tolerates equal timestamps and rows moving between pages.
        # A periodic full reconciliation also refreshes old records.
        mark = None
        if baseline and baseline.watermark:
            mark = format_time(datetime.fromisoformat(baseline.watermark) - POLL_OVERLAP)
        # The first poll of a process is a full walk: rows nobody touched while it was down are
        # as old as the downtime, and an incremental poll never reads them, so the merge gate
        # would call their pull requests stale until the next scheduled reconciliation.
        full = not (
            baseline
            and baseline.watermark
            and baseline.generation % RECONCILE_EVERY
            and self._reconciled
        )
        if held is not None and baseline is not None and baseline.watermark:
            full = False  # a hold reads only what a verdict needs, and a full walk is many pages
        if not full:
            return await self._poll_incremental(client, baseline, mark, retry)
        return await self._walk(client, baseline, mark, retry)

    async def _held_until(self) -> datetime | None:
        until = await hold_until(self._ledger, self._repo, self._clock.now(), self._budget)
        self._ledger.set_github_hold(format_time(until) if until is not None else None)
        return until

    async def _keeps_verdict_fresh(self) -> bool:
        """Whether a hold still spends: only while a merge verdict is open and the reserve lasts."""
        if self._budget is not None and not self._budget.reserve_ok():
            return False
        return bool(await merge_verdict_live(self._ledger))

    async def _note_spend(self) -> None:
        """Log what the cycle spent, and cross the floor's two lines in the log and the ledger."""
        budget = self._budget
        if budget is None:
            return
        spent = budget.take_spend()
        cycle = spent.pop(CYCLE, 0)
        if cycle or spent:
            # Reads that do not follow poll_seconds (a merge-gate confirm, a head lookup, the
            # ticket tree) are told apart, so an owner knows whether to change the interval.
            on_demand = ", ".join(f"{name} {count}" for name, count in sorted(spent.items()))
            log.info(
                "GitHub poll cycle made %d requests%s; last X-RateLimit-Remaining seen: %s of %s",
                cycle,
                f", on demand since the last cycle: {on_demand}" if on_demand else "",
                budget.remaining if budget.remaining is not None else "unknown",
                budget.limit if budget.limit is not None else "unknown",
                extra={"project": self._ledger.project_id},
            )
        if budget.holding():
            await enter_hold(self._ledger, self._clock, self._repo, budget)
        # The hold's own line covers a reading that dropped straight under the floor.
        deferred = not budget.optional_ok() and not budget.holding()
        if deferred and not self._optional_deferred:
            log.warning(
                "GitHub rate limit down to %s of %s, under twice the floor of %d: deferring "
                "optional reads (deployments, Kodus, merge-commit backfill, kept job logs)",
                budget.remaining,
                budget.limit,
                budget.floor.resolve(budget.limit),
                extra={"project": self._ledger.project_id},
            )
        self._optional_deferred = deferred

    async def _cooldown_until(self) -> datetime | None:
        retries = (
            await self._ledger.fetch_retry(self._repo, PULL_REQUESTS),
            await self._ledger.fetch_retry(self._repo, DETAILS),
        )
        return max((datetime.fromisoformat(row.until) for row in retries if row), default=None)

    async def _poll_incremental(
        self,
        client: httpx.AsyncClient,
        baseline: FetchCursor | None,
        floor: str | None,
        retry: FetchRetry | None,
        *,
        keep_generation: bool = False,
    ) -> bool:
        try:
            token = await self._credential.token()
            pulls = await self._fetcher.fetch(client, token, floor)
        except (GitHubUnavailable, httpx.RequestError) as exc:
            await self._fail(exc, retry)
            return False
        as_of = format_time(self._clock.now())
        committed = await self._ledger.commit_github_pull_poll(
            self._repo, baseline, pulls, as_of, keep_generation=keep_generation
        )
        if committed:
            self._retry_at = None
        return committed

    async def _walk(
        self,
        client: httpx.AsyncClient,
        baseline: FetchCursor | None,
        crossing: str | None,
        retry: FetchRetry | None,
    ) -> bool:
        """Read every page and commit each as it arrives.

        The list cursor is saved when the walk can claim what it covers: at the end, or earlier
        when a walk that has a baseline reaches rows older than an incremental poll would read.
        """
        first = baseline is None
        expected = baseline
        done = seen = 0
        watermark = "" if baseline is None else baseline.watermark
        crossed = False
        try:
            token = await self._credential.token()
            async for page in self._fetcher.pages(client, token, None, crossing=crossing):
                done += 1
                seen += len(page.pulls)
                watermark = max((watermark, *(pull.updated_at for pull in page.pulls)))
                as_of = format_time(self._clock.now())
                cursor: FetchCursor | None = None
                progress: PullBackfill | None = PullBackfill(done, page.total, seen)
                if page.final:
                    progress = None
                    generation = 1 if baseline is None else baseline.generation + 1
                    cursor = FetchCursor(watermark, as_of, generation)
                elif page.crossed and baseline is not None and not crossed:
                    # Same generation: a crash before the end still repeats the full walk.
                    cursor = FetchCursor(watermark, as_of, baseline.generation)
                if not await self._ledger.commit_github_pull_page(
                    self._repo,
                    expected,
                    page.pulls,
                    as_of,
                    first=first,
                    final=page.final,
                    progress=progress,
                    cursor=cursor,
                ):
                    await self._ledger.clear_github_pull_backfill(self._repo)
                    return False
                if cursor is not None:
                    expected = cursor
                    crossed = True
                if page.final:
                    self._retry_at = None
                    self._reconciled = True
                    self._walk_finished()
                    return True
                if self._budget is not None and self._budget.holding():
                    # A walk reads every page of a long list. Pages already projected stay; the
                    # hold is saved when the cycle ends, and the walk starts again after the reset.
                    await self._ledger.clear_github_pull_backfill(self._repo)
                    return False
        except (GitHubUnavailable, httpx.RequestError) as exc:
            # Pages already projected stay; the cursor is as the last commit left it.
            await self._ledger.clear_github_pull_backfill(self._repo)
            await self._fail(exc, retry)
        return False

    async def _fail(
        self, exc: GitHubUnavailable | httpx.RequestError, retry: FetchRetry | None
    ) -> None:
        if isinstance(exc, GitHubRateLimited):
            backoff = retry.next_backoff if retry is not None else 60
            self._retry_at = exc.retry_at(self._clock.now(), backoff)
            deadline = FetchRetry(format_time(self._retry_at), min(backoff * 2, 900))
            await self._ledger.run(
                "system", lambda uow: uow.save_fetch_retry(self._repo, PULL_REQUESTS, deadline)
            )
            if self._budget is not None:
                self._budget.note_cooldown(self._retry_at)
        reason = str(exc) if isinstance(exc, GitHubUnavailable) else "GitHub request failed"
        if self._ledger.github_error != reason:
            log.warning(reason, extra={"project": self._ledger.project_id})
        await self._ledger.set_github_error(reason)

    async def run(
        self,
        after_pull: Callable[[httpx.AsyncClient], Awaitable[None]] | None = None,
        *,
        forced: ForcedPoll | None = None,
    ) -> None:
        async with repository_client(self._credential) as client:
            while True:
                began = self._clock.now()
                if self._wake is not None:
                    self._wake.cycle_started()
                await self._note_cycle_began(began)
                committed = await self.poll(client)
                if committed and after_pull is not None:
                    await after_pull(client)
                    if self._wake is not None:
                        self._wake.cycle_covered()
                await self._refresh_default_branch()
                # The log sweep costs no request, so every cycle runs it, whatever the poll did.
                # It follows the detail pass, which has then raised a red main's item.
                await self._ledger.run("system", lambda uow: sweep_job_logs(uow, self._repo))
                await self._note_spend()
                # A wall clock stepped back during the cycle must not lengthen the wait.
                took = max(0.0, (self._clock.now() - began).total_seconds())
                if self._retry_at is None:
                    # The detail pass can start a cooldown after the list poll read its own.
                    until = await self._cooldown_until()
                    if until is not None and until > self._clock.now():
                        self._retry_at = until
                if self._retry_at is None:
                    # Count the cycle's own work against the interval, so a slow detail pass
                    # does not stretch the cadence; the rest keeps a slow cycle from spinning.
                    delay = max(self._seconds - took, self._seconds / REST_DIVISOR)
                    if committed:
                        # A cooldown or a failed poll says nothing about how long a cycle takes.
                        await self._note_cycle(took, took + delay)
                else:
                    delay = max(self._seconds, (self._retry_at - self._clock.now()).total_seconds())
                if not (committed and self._retry_at is None):
                    await self._note_cycle_ended()  # no measure: the cycle is not in progress
                if self._wake is None or forced is None:
                    await _sleep(delay)
                else:
                    await self._rest(client, delay, forced)

    async def _rest(self, client: httpx.AsyncClient, delay: float, forced: ForcedPoll) -> None:
        """Wait out the interval, running batches of webhook hints until its fixed deadline.

        The deadline is fixed before any forced work, so the next scheduled cycle starts on time
        however much forced work runs: a forced poll stops at its next request once it is due.
        Forced work waits until this process has finished its first full walk.
        """
        wake = self._wake
        assert wake is not None
        deadline = wake.now() + delay
        while (now := wake.now()) < deadline:
            wake.changed.clear()
            batch = wake.take() if self._reconciled else None
            if batch is not None:
                allowance = ForcedAllowance(wake, self._budget, deadline)
                if self._budget is None:
                    await forced(
                        client, batch, list_poll=self._forced_list_poll, on_start=wake.record_start
                    )
                else:
                    with self._budget.calling("webhook"), self._budget.admitting(allowance):
                        await forced(
                            client,
                            batch,
                            list_poll=self._forced_list_poll,
                            on_start=wake.record_start,
                        )
                await self._refresh_default_branch()
                continue
            until = deadline
            if self._reconciled and (due := wake.next_time()) is not None:
                until = min(until, due)
            await _wait(wake.changed, max(0.0, until - now))

    async def _forced_list_poll(self, client: httpx.AsyncClient) -> None:
        """The incremental list poll of a repository-wide hint; nothing when a walk is due.

        It keeps the cursor's generation, so hints never bring the next full walk forward.
        """
        baseline = await self._ledger.fetch_cursor(self._repo, PULL_REQUESTS)
        if not (
            baseline
            and baseline.watermark
            and baseline.generation % RECONCILE_EVERY
            and self._reconciled
        ):
            return  # a full walk is due: it is the scheduled cycle's
        mark = format_time(datetime.fromisoformat(baseline.watermark) - POLL_OVERLAP)
        retry = await self._ledger.fetch_retry(self._repo, PULL_REQUESTS)
        await self._poll_incremental(client, baseline, mark, retry, keep_generation=True)

    async def _refresh_default_branch(self) -> None:
        """Give the hint queue the default branch the projection records, for push deliveries."""
        if self._wake is None:
            return
        main = await self._ledger.github_resource(self._repo, MAIN)
        branch = main.attributes.get("branch") if main is not None else None
        self._wake.default_branch = branch if isinstance(branch, str) and branch else None

    def _walk_finished(self) -> None:
        now = self._clock.now()
        if self._walked_at is not None:
            self._walk_gaps.append(max(0.0, (now - self._walked_at).total_seconds()))
        self._walked_at = now

    async def _note_cycle_began(self, began: datetime) -> None:
        """Tell the merge gate a cycle is in progress, and since when.

        Until a cycle has finished nothing says how often evidence is refreshed, and the time
        since this one began is a lower bound on it. The gate widens its window to that bound
        until the cycle's own measure replaces it.
        """
        if self._periods:
            return  # this process has measured a cycle; the gate goes by the measure
        self._marked = True
        await self._write_cycle(began=format_time(began))

    async def _note_cycle_ended(self) -> None:
        """A cycle that gave no measure (a cooldown, a failed poll) is no longer in progress."""
        if self._marked:
            self._marked = False
            await self._write_cycle(began=None)

    async def _write_cycle(self, *, began: str | None) -> None:
        now = format_time(self._clock.now())

        async def save(uow: UnitOfWork) -> None:
            current = await uow.github_resource(self._repo, POLL_CYCLE, "")
            attributes = dict(current.attributes) if current is not None else {}
            if began is None and "began" not in attributes:
                return
            attributes.pop("began", None)
            if began is not None:
                attributes["began"] = began
            await uow.save_github_resource(
                self._repo, POLL_CYCLE, "", GitHubResource((), attributes=attributes, as_of=now)
            )

        await self._ledger.run("system", save)

    async def _note_cycle(self, took: float, period: float) -> None:
        """Tell the merge gate how often evidence is refreshed, and say when that is too slow.

        Each input is refreshed once a cycle, so its age just before the refresh is the period.
        The gate widens its evidence window to fit the longest of the last few periods, so one
        fast cycle does not shrink it again.
        """
        self._periods.append(period)
        self._marked = False  # this record replaces the mark of the cycle in progress
        longest = max(self._periods)
        now = self._clock.now()
        attributes: dict[str, Any] = {"period": math.ceil(longest)}
        if self._walked_at is not None:
            # A pull request row nothing touched is as old as the time since the last full walk,
            # however fast the cycles are now, so the gate needs the longest span, not the period.
            span = max((now - self._walked_at).total_seconds(), *self._walk_gaps, 0.0)
            attributes["walk_span"] = math.ceil(span)
        resource = GitHubResource((), attributes=attributes, as_of=format_time(now))
        changed = attributes["period"] != self._told_period
        self._told_period = attributes["period"]

        async def save(uow: UnitOfWork) -> None:
            await uow.save_github_resource(self._repo, POLL_CYCLE, "", resource)
            if changed:
                # A new window changes what the merge controller may conclude from evidence it
                # already holds, so it judges every open pull request again.
                uow.all_merge_pulls = True

        await self._ledger.run("system", save)
        configured = timedelta(seconds=FRESHNESS_INTERVALS * self._seconds)
        if took <= configured.total_seconds() - self._seconds / REST_DIVISOR:
            return
        # The cycle outlasts the window the gate would have without the measure.
        if self._overrun_began is None:
            self._overrun_began = now
        self._overruns += 1
        self._slowest = max(self._slowest, took)
        if self._reported is not None and now - self._reported < OVERRUN_REPORT_EVERY:
            return
        window = evidence_window(configured, longest)
        over_cap = took + self._seconds / REST_DIVISOR > window.total_seconds()
        minutes = max(1, round((now - self._overrun_began).total_seconds() / 60))
        log.warning(
            "%d GitHub polling cycles in the last %d min took up to %d s, longer than the "
            "merge gate's %d s freshness window; %s",
            self._overruns,
            minutes,
            self._slowest,
            configured.total_seconds(),
            f"even the stretched {window.total_seconds():.0f} s window (the cap is "
            f"{MAX_WINDOW.total_seconds():.0f} s) is too short, so merge_gate refuses stale "
            "evidence until a cycle fits inside it"
            if over_cap
            else f"the window stretches to {window.total_seconds():.0f} s to fit",
            extra={"project": self._ledger.project_id},
        )
        self._reported = now
        self._overrun_began = None
        self._overruns = 0
        self._slowest = 0.0
