"""Attribute and read an Actions job's reserved JUnit artifact."""

import asyncio
import hashlib
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from typing import Literal, NoReturn, cast

import httpx

from plotroom.adapters.github import GitHubUnavailable
from plotroom.adapters.github.junit_xml import JUnitEvidenceError, junit_evidence
from plotroom.adapters.github.read import (
    GitHubNotFound,
    GitHubReadClient,
    Row,
    number,
    obj,
    string,
)

MAX_JOBS = 300
MAX_ARCHIVE = 1024 * 1024
DOWNLOAD_TIMEOUT = 15.0
# Each read of a lookup has its own bound; the lookup as a whole runs on the poll's budget. A
# re-run attempt's job list alone can take most of five seconds.
STEP_SECONDS = 6.0
# A late attempt of a much re-run workflow lists its jobs in about six seconds, so a list page
# gets two bounds: a read cut off at its bound keeps nothing.
LIST_PAGE_READS = 2
# One completed run's artifacts are listed whole, up to this many pages of 100.
MAX_ARTIFACT_PAGES = 3
JUNIT_PREFIX = "plotroom-junit-"
CACHED_ATTEMPTS = 64  # finished attempts' job lists kept across polls
CACHED_JOBS = 4096  # completed jobs' own reads kept across polls
# GitHub stops a job on a hosted runner after six hours of execution, so a run's latest attempt
# that has not completed this long after it began is taken as stalled.
STALLED_RUN_HOURS = 6


async def _step[T](read: Awaitable[T], *, reads: int = 1) -> T:
    async with asyncio.timeout(reads * STEP_SECONDS):
        return await read


class JUnitFinal(JUnitEvidenceError):
    """A refusal that rests on data no later read can change: completed jobs and attempts,
    artifacts and digest-verified reports. The check's JUnit is not read again."""


class JUnitRunStalled(JUnitFinal):
    """The run's latest attempt has not completed ``STALLED_RUN_HOURS`` after it began. Its
    checks' reports are not waited for; every check of the run shares this one cause."""


class JUnitCache:
    """What a lookup reads that no later read can change, kept across polls by the detail
    poller: a finished attempt's job list, and a completed job's own read. Both are bounded,
    oldest out first, and both are lost with the daemon, which only costs the reads again."""

    def __init__(self) -> None:
        self.jobs: OrderedDict[tuple[int, int], list[Row]] = OrderedDict()
        self.job_reads: OrderedDict[int, Row] = OrderedDict()

    def keep_jobs(self, run: int, attempt: int, jobs: list[Row]) -> None:
        self.jobs[(run, attempt)] = jobs
        self.jobs.move_to_end((run, attempt))
        while len(self.jobs) > CACHED_ATTEMPTS:
            self.jobs.popitem(last=False)

    def keep_job(self, check_id: int, job: Row) -> None:
        self.job_reads[check_id] = job
        self.job_reads.move_to_end(check_id)
        while len(self.job_reads) > CACHED_JOBS:
            self.job_reads.popitem(last=False)


class JUnitReader:
    """Reuse checked run and attempt metadata within one check-list refresh.

    ``attributed`` holds each check's verified job, from a finished attempt, as soon as it is
    verified: a lookup cut off after that point keeps it for the next poll. ``cache`` keeps
    what cannot change across polls (``JUnitCache``); without one, a reader keeps its own.
    ``charge`` is called before each request, so a lookup answered from what is held costs
    the poll nothing; it may raise to refuse the request. ``direct`` holds the completed jobs
    this reader's lookups read on their own, for checks no attempt list covers. ``now`` is when
    the poll began, which judges a stalled run; without it no run is taken as stalled. ``said``
    holds the causes a lookup of this reader has logged that every check of a run shares.
    """

    def __init__(
        self,
        api: GitHubReadClient,
        client: httpx.AsyncClient,
        token: str,
        cache: JUnitCache | None = None,
        *,
        now: datetime | None = None,
    ) -> None:
        self.api = api
        self.client = client
        self.token = token
        self.cache = cache if cache is not None else JUnitCache()
        self.shared = cache is not None  # what this reader keeps outlasts its poll
        self.charge: Callable[[], None] = lambda: None
        self.runs: dict[int, Row] = {}
        self.jobs: dict[tuple[int, int], list[Row]] = {}
        self.attributed: dict[int, Row] = {}
        self.direct: dict[int, Row] = {}
        self.artifacts: dict[int, list[Row] | None] = {}
        self.now = now
        self.said: set[str] = set()

    async def _run(self, suite: int) -> Row:
        if suite not in self.runs:
            self.charge()
            runs, more = await _step(
                self.api.page(
                    self.client,
                    self.token,
                    "/actions/runs",
                    1,
                    key="workflow_runs",
                    params={"check_suite_id": suite},
                    verify_total=True,
                )
            )
            if more or len(runs) != 1 or number(runs[0]["check_suite_id"]) != suite:
                raise JUnitEvidenceError(
                    "GitHub could not attribute the check suite to one Actions run"
                )
            self.runs[suite] = runs[0]
            run_id = number(runs[0]["id"])
            # The lists an earlier poll kept for this run serve this poll's checks too.
            for (listed, attempt), jobs in self.cache.jobs.items():
                if listed == run_id and _finished(runs[0], attempt):
                    self.jobs.setdefault((listed, attempt), jobs)
        return self.runs[suite]

    async def _run_artifacts(self, run: Row) -> list[Row] | None:
        """All of a run's artifacts, read once per poll; None when it has more than
        ``MAX_ARTIFACT_PAGES`` pages of them. Asked only for a completed run, or for a check whose
        attempt has ended: that attempt's artifacts are all listed, whatever a later one uploads."""
        run_id = number(run["id"])
        if run_id not in self.artifacts:
            listed: list[Row] | None = []
            for page in range(1, MAX_ARTIFACT_PAGES + 1):
                self.charge()
                rows, more = await _step(
                    self.api.page(
                        self.client,
                        self.token,
                        f"/actions/runs/{run_id}/artifacts",
                        page,
                        key="artifacts",
                        verify_total=True,
                    )
                )
                listed.extend(rows)
                if not more:
                    break
            else:
                listed = None
            self.artifacts[run_id] = listed
        return self.artifacts[run_id]

    async def _jobs(self, run: int, attempt: int, *, finished: bool = False) -> list[Row]:
        key = (run, attempt)
        if key not in self.jobs and finished and key in self.cache.jobs:
            self.jobs[key] = self.cache.jobs[key]
        if key not in self.jobs:
            jobs: list[Row] = []
            ids: set[int] = set()
            listing = aiter(
                self.api.pages(
                    self.client,
                    self.token,
                    f"/actions/runs/{run}/attempts/{attempt}/jobs",
                    key="jobs",
                    verify_total=True,
                    verify_boundaries=True,
                )
            )
            while True:
                # Rows within a page cost nothing. Each page is a request, and a later page is
                # read with the page before it again, to confirm their boundary.
                new_page = not jobs or not len(jobs) % 100
                if new_page:
                    self.charge()
                bounds = (2 if jobs else 1) * LIST_PAGE_READS if new_page else 1
                try:
                    job = await _step(anext(listing), reads=bounds)
                except StopAsyncIteration:
                    break
                # A repeated job is a faulty read, not a long list: refuse it before the limit.
                job_id = number(job["id"])
                if job_id in ids:
                    raise JUnitEvidenceError("GitHub returned duplicate Actions jobs")
                ids.add(job_id)
                jobs.append(job)
                if len(jobs) > MAX_JOBS:
                    # A job list only grows, so an attempt over the limit stays over it.
                    raise JUnitFinal("Actions attempt exceeded the JUnit job limit")
            self.jobs[key] = jobs
            if finished:
                self.cache.keep_jobs(run, attempt, jobs)
        return self.jobs[key]

    def _check_id(self, job: Row) -> int:
        prefix = f"{self.api.endpoint}/check-runs/".lower()
        url = string(job["check_run_url"]).lower()
        check_id = url.removeprefix(prefix)
        if url == check_id or not re.fullmatch(r"[1-9][0-9]{0,18}", check_id):
            raise JUnitEvidenceError("GitHub returned an invalid Actions job check link")
        return number(int(check_id))

    async def _own_job(self, run: int, attempts: int, check: Row) -> tuple[int, str]:
        """Read the check's own job: its attempt and name, verified against the check.

        An Actions job's id is its check run's id. Reading it directly bounds the requests
        per check, however many times the run was re-run. A completed job's read is kept
        across polls.
        """
        check_id = number(check["id"])
        job = self.cache.job_reads.get(check_id)
        if job is None:
            self.charge()
            try:
                job = obj(
                    await _step(self.api.get(self.client, self.token, f"/actions/jobs/{check_id}"))
                )
            except GitHubNotFound:
                raise JUnitFinal("The check is not an Actions job") from None
        attempt = number(job["run_attempt"])
        if (
            number(job["id"]) != check_id
            or self._check_id(job) != check_id
            or number(job["run_id"]) != run
            or string(job["head_sha"]) != check["head_sha"]
        ):
            raise JUnitFinal("Actions job identity contradicts the check")
        if (
            attempt > attempts
            or job["status"] != "completed"
            or job["conclusion"] != check["conclusion"]
        ):
            raise JUnitEvidenceError("GitHub returned inconsistent Actions job evidence")
        name = string(job["name"])
        if not name:
            raise JUnitFinal("Actions job name is empty or not unique within its attempt")
        if check_id not in self.cache.job_reads:
            self.cache.keep_job(check_id, job)
        self.direct[check_id] = job
        return attempt, name

    async def _listed_job(
        self, run: int, attempt: int, check: Row, name: str, *, finished: bool
    ) -> None:
        """Verify the job in its attempt's list: listed once, consistent, its name unique."""
        check_id = number(check["id"])
        job = self.direct[check_id]
        jobs = await self._jobs(run, attempt, finished=finished)
        listed = [row for row in jobs if number(row["id"]) == check_id]
        if len(listed) != 1:
            # The direct read found the job, so the listing may yet catch up: read it again.
            self._forget_jobs(run, attempt)
            raise JUnitEvidenceError("The check's Actions job is not listed in its own attempt")
        (row,) = listed
        if (
            self._check_id(row) != check_id
            or number(row["run_id"]) != run
            or row["head_sha"] != check["head_sha"]
            or number(row.get("run_attempt", attempt)) != attempt
            or string(row["name"]) != name
            or row["status"] != job["status"]
            or row["conclusion"] != job["conclusion"]
        ):
            self._forget_jobs(run, attempt)
            raise JUnitEvidenceError("GitHub returned inconsistent Actions job evidence")
        if not name or [string(other["name"]) for other in jobs].count(name) != 1:
            raise JUnitFinal("Actions job name is empty or not unique within its attempt")

    def _forget_jobs(self, run: int, attempt: int) -> None:
        """Keep a list a check could not be verified against for this poll only, as before the
        cache: a retry on a later poll reads it again."""
        self.cache.jobs.pop((run, attempt), None)

    async def _attribute(self, run: Row, attempt: int, check: Row, name: str) -> None:
        """Verify the job in its attempt's list and, for a finished attempt, keep it."""
        run_id = number(run["id"])
        finished = _finished(run, attempt)
        await self._listed_job(run_id, attempt, check, name, finished=finished)
        if finished:
            # A finished attempt's job list no longer changes, so neither does this.
            self.attributed[number(check["id"])] = {"run": run_id, "attempt": attempt, "name": name}

    def known_job(self, check: Row, suite: int) -> Row | None:
        """Attribute a check from a finished attempt's job list this reader already holds.

        No request is made. A row that does not carry its own attempt, or that falls short of
        anything the direct read verifies, is left to the direct read.
        """
        run = self.runs.get(suite)
        if run is None:
            return None
        try:
            run_id, check_id = number(run["id"]), number(check["id"])
            if string(run["head_sha"]) != check["head_sha"]:
                return None
            found = [
                (attempt, jobs, row)
                for (listed_run, attempt), jobs in self.jobs.items()
                if listed_run == run_id
                for row in jobs
                if number(row["id"]) == check_id
            ]
            if len(found) != 1:
                return None
            ((attempt, jobs, row),) = found
            name = string(row["name"])
            if (
                not _finished(run, attempt)
                or "run_attempt" not in row
                or number(row["run_attempt"]) != attempt
                or self._check_id(row) != check_id
                or number(row["run_id"]) != run_id
                or row["head_sha"] != check["head_sha"]
                or row["status"] != "completed"
                or row["conclusion"] != check["conclusion"]
                or not name
                or [string(other["name"]) for other in jobs].count(name) != 1
            ):
                return None
        except KeyError, TypeError, ValueError:
            return None
        return {"run": run_id, "attempt": attempt, "name": name}

    def known_no_report(self, check: Row, suite: int, completed_at: object) -> bool:
        """Whether what this reader already read answers the check with ``no_report``, at no
        request: its run is completed, or the check completed before the run's latest attempt
        began, and the run's artifacts, listed by another check's lookup, hold no report.

        A listing is only kept for a run that lookup found to be this repository's own.
        """
        run = self.runs.get(suite)
        if run is None:
            return False
        try:
            if string(run["head_sha"]) != check["head_sha"]:
                return False
            completed = run.get("status") == "completed"
            if not (completed or _ended_before_latest_attempt(run, completed_at)):
                return False
            run_id = number(run["id"])
        except KeyError, TypeError, ValueError:
            return False
        listing = self.artifacts.get(run_id)
        return listing is not None and not any(
            str(row.get("name", "")).startswith(f"{JUNIT_PREFIX}{run_id}-") for row in listing
        )

    async def evidence(
        self,
        check: Row,
        suite: int,
        *,
        passed: bool,
        job: object = None,
        completed_at: object = None,
    ) -> list[Row] | Literal["pending", "no_report"] | None:
        """Return a report, the state of a missing artifact, or None for ineligibility.

        ``job`` is the check's job as an earlier poll verified it. The run is still read and
        checked; only the job read and its attempt's list are skipped. ``completed_at`` is when
        the check completed, in epoch seconds, which says whether its attempt has ended.
        """
        run = await self._run(suite)
        repository = obj(run["repository"])
        head_repository = obj(run["head_repository"])
        repository_id = number(repository["id"])
        head_id = number(head_repository["id"])
        project_name = self.api.repository.lower()
        head_name = string(head_repository["full_name"]).lower()
        run_id, attempts = number(run["id"]), number(run["run_attempt"])
        sha = check["head_sha"]
        if string(run["head_sha"]) != sha:
            # A run's head never changes: this run is not the check's.
            raise JUnitFinal("Actions run does not match the check head")
        if (
            string(repository["full_name"]).lower() != project_name
            or not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", head_name)
            or (head_name == project_name) != (head_id == repository_id)
        ):
            # Names can change with a rename, so a mismatch may read differently later.
            raise JUnitEvidenceError("Actions run does not match the repository")
        if head_id != repository_id:
            # The run is positively identified as using a foreign head.
            return None
        completed = run.get("status") == "completed"
        # A job cannot complete before its own attempt begins, so a check that completed before
        # the run's latest attempt began ran in an earlier attempt, which has ended.
        ended = not completed and _ended_before_latest_attempt(run, completed_at)
        # A live attempt past the limit is no longer waited for, but a report already uploaded
        # is still read: the stall stands only where the report would otherwise be pending.
        stall = self._stall(run, run_id, completed_at) if not completed and not ended else None
        stored = _stored_job(job, run_id, attempts)
        listing = (
            await self._run_artifacts(run) if completed or ended or stall is not None else None
        )
        if (
            stored is None
            and listing is not None
            and not any(
                str(row.get("name", "")).startswith(f"{JUNIT_PREFIX}{run_id}-") for row in listing
            )
        ):
            # A run whose artifacts include no report has none for any job of an ended attempt,
            # since an attempt's artifacts are uploaded within it: for a completed run, none for
            # any of its jobs. One read answers for all such checks, with no read of their jobs.
            # In a stalled run, none was uploaded in time for any of its checks.
            if stall is not None:
                _refuse_stalled(stall)
            return "no_report"
        listed = stored is not None
        if stored is not None:
            attempt, job_name = stored
        else:
            attempt, job_name = await self._own_job(run_id, attempts, check)
            if check["conclusion"] in ("failure", "timed_out"):
                # A failed job's attempt list also gives the poll the job's place among its
                # attempt's other failures, for one candidate per execution and for roll-ups.
                await self._attribute(run, attempt, check, job_name)
                listed = True
        name = f"{JUNIT_PREFIX}{run_id}-{attempt}-{hashlib.sha256(job_name.encode()).hexdigest()}"
        if listing is not None:
            artifacts, more = [row for row in listing if row.get("name") == name], False
        else:
            self.charge()
            artifacts, more = await _step(
                self.api.page(
                    self.client,
                    self.token,
                    f"/actions/runs/{run_id}/artifacts",
                    1,
                    key="artifacts",
                    params={"name": name},
                    verify_total=True,
                )
            )
        if more or len(artifacts) > 1:
            raise JUnitEvidenceError("GitHub returned ambiguous JUnit artifacts")
        if not artifacts:
            # A completed job can still belong to a live workflow attempt. The run row
            # describes its latest attempt, and a newer attempt means this one has ended.
            # No artifact has the job's name, so no job of that name has a report: the
            # attempt's list, which only proves the name unique, is not needed.
            if _finished(run, attempt):
                return "no_report"
            if stall is not None:
                _refuse_stalled(stall)
            return "pending"
        if not listed:
            await self._attribute(run, attempt, check, job_name)
        artifact = artifacts[0]
        context = obj(artifact["workflow_run"])
        size = number(artifact["size_in_bytes"])
        digest = string(artifact["digest"])
        if (
            artifact["name"] != name
            or type(artifact["expired"]) is not bool
            or number(context["id"]) != run_id
            or number(context["repository_id"]) != repository_id
            or number(context["head_repository_id"]) != repository_id
            or context["head_sha"] != sha
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        ):
            raise JUnitEvidenceError("GitHub returned inconsistent JUnit artifact metadata")
        # A verified artifact does not change once uploaded, and an expired one stays expired.
        if artifact["expired"]:
            raise JUnitFinal("JUnit artifact expired")
        if size > MAX_ARCHIVE:
            raise JUnitFinal("JUnit artifact exceeded the size limit")
        self.charge()
        location = await _step(
            self.api.artifact_location(self.client, self.token, number(artifact["id"]))
        )
        self.charge()
        archive = await _step(_download(_download_url(location, self.api.api_url), size))
        if f"sha256:{hashlib.sha256(archive).hexdigest()}" != digest:
            raise JUnitEvidenceError("JUnit artifact digest did not match")
        # The bytes are the uploaded report: a report that cannot be used never becomes usable.
        try:
            return junit_evidence(archive, passed=passed)
        except JUnitEvidenceError as exc:
            raise JUnitFinal(str(exc)) from None
        except ValueError:
            raise JUnitFinal("JUnit report could not be decoded") from None

    def _stall(self, run: Row, run_id: int, completed_at: object) -> JUnitRunStalled | None:
        """The refusal for a check of a live attempt that has not completed ``STALLED_RUN_HOURS``
        after it began (one the check completed at or after), or None. The cause names only the
        run, its status and its start, so every check of the run shares it: it is said once a
        poll, and carried as the checks' final state. A missing or malformed time stalls nothing.
        """
        started = _timestamp(run.get("run_started_at"))
        if (
            self.now is None
            or started is None
            or type(completed_at) not in (int, float)
            or cast("float", completed_at) < started.timestamp()
            or self.now - started <= timedelta(hours=STALLED_RUN_HOURS)
        ):
            return None
        status = run.get("status")
        if not isinstance(status, str) or not re.fullmatch(r"[a-z_]{1,32}", status):
            status = "not completed"
        return JUnitRunStalled(
            f"Actions run {run_id} is {status} since {started.strftime('%Y-%m-%dT%H:%M:%SZ')}, "
            f"over {STALLED_RUN_HOURS} hours"
        )


def _refuse_stalled(stall: JUnitRunStalled) -> NoReturn:
    """Raise a stall from one place, so every check of the run carries the same cause."""
    raise stall


def _timestamp(value: object) -> datetime | None:
    """An ISO 8601 time with an offset, in UTC; None when it is missing or cannot be read."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.utcoffset() is not None else None


def _ended_before_latest_attempt(run: Row, completed_at: object) -> bool:
    """Whether a check completed before the run's latest attempt began. A missing or malformed
    time, or a run of one attempt, which has no earlier attempt, says it has not."""
    started = _timestamp(run.get("run_started_at"))
    return (
        started is not None
        and type(completed_at) in (int, float)
        and number(run["run_attempt"]) > 1
        and cast("float", completed_at) < started.timestamp()
    )


def _finished(run: Row, attempt: int) -> bool:
    """Whether an attempt has ended: the run row describes its latest attempt."""
    return attempt < number(run["run_attempt"]) or run.get("status") == "completed"


def _stored_job(job: object, run: int, attempts: int) -> tuple[int, str] | None:
    """A stored job that still fits its run, or None to read it again."""
    if not isinstance(job, dict):
        return None
    stored = cast("dict[str, object]", job)
    attempt, name = stored.get("attempt"), stored.get("name")
    if (
        stored.get("run") != run
        or type(attempt) is not int
        or not 0 < attempt <= attempts
        or not isinstance(name, str)
        or not name
    ):
        return None
    return attempt, name


def _loopback_origin(url: httpx.URL, api: httpx.URL) -> bool:
    if (url.scheme, url.host, url.port) != (api.scheme, api.host, api.port):
        return False
    try:
        return ip_address(api.host).is_loopback
    except ValueError:
        return False


def _download_url(value: str, api_url: str, *, extra_hosts: str | None = None) -> httpx.URL:
    if any(ord(character) <= 32 or ord(character) >= 127 for character in value) or any(
        character in value for character in ("\\", "#")
    ):
        raise JUnitEvidenceError("Invalid JUnit download location")
    url = httpx.URL(value)
    if url.userinfo or url.scheme not in {"https", "http"}:
        raise JUnitEvidenceError("Invalid JUnit download origin")
    if _loopback_origin(url, httpx.URL(api_url)):
        return url
    azure_blob = re.fullmatch(r"[a-z0-9]{3,24}\.blob\.core\.windows\.net", url.host)
    if (
        url.scheme == "https"
        and url.port is None
        and (
            url.host == "results-receiver.actions.githubusercontent.com"
            or azure_blob
            or (extra_hosts is not None and re.fullmatch(extra_hosts, url.host) is not None)
        )
    ):
        return url
    raise JUnitEvidenceError("Untrusted JUnit download origin")


async def _download(url: httpx.URL, size: int) -> bytes:
    # A fresh transport has no credentials, cookies, proxies or redirects. Sending
    # directly also keeps the signed location out of the HTTPX request logger.
    request = httpx.Request("GET", url, headers={"Accept-Encoding": "identity"})
    async with (
        asyncio.timeout(DOWNLOAD_TIMEOUT),
        httpx.AsyncHTTPTransport(trust_env=False) as transport,
    ):
        response = await transport.handle_async_request(request)
        try:
            if (
                response.status_code != 200
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
            ):
                raise GitHubUnavailable("JUnit artifact download was unavailable")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > size:
                    raise GitHubUnavailable("JUnit artifact download exceeded its declared size")
                body.extend(chunk)
            if len(body) != size:
                raise GitHubUnavailable("JUnit artifact download was incomplete")
            return bytes(body)
        finally:
            await response.aclose()


async def download_chunks(url: httpx.URL, limit: int, on_chunk: Callable[[bytes], None]) -> int:
    """Download a body without credentials, handing each chunk to ``on_chunk`` as it arrives.

    Returns the body's size. A body over ``limit`` bytes is refused.
    """
    request = httpx.Request("GET", url, headers={"Accept-Encoding": "identity"})
    async with (
        asyncio.timeout(DOWNLOAD_TIMEOUT),
        httpx.AsyncHTTPTransport(trust_env=False) as transport,
    ):
        response = await transport.handle_async_request(request)
        try:
            if (
                response.status_code != 200
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
            ):
                raise GitHubUnavailable("job log download was unavailable")
            total = 0
            async for chunk in response.aiter_raw():
                total += len(chunk)
                if total > limit:
                    raise GitHubUnavailable("job log download exceeded its limit")
                on_chunk(chunk)
                await asyncio.sleep(0)  # a large log is read in many chunks; let others run
            return total
        finally:
            await response.aclose()
