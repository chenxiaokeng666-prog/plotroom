"""Attribute and read an Actions job's reserved JUnit artifact."""

import asyncio
import hashlib
import re
from collections.abc import Callable
from ipaddress import ip_address
from typing import Literal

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


class JUnitFinal(JUnitEvidenceError):
    """A refusal that rests on data no later read can change: completed jobs and attempts,
    artifacts and digest-verified reports. The check's JUnit is not read again."""


class JUnitReader:
    """Reuse checked run and attempt metadata within one check-list refresh."""

    def __init__(self, api: GitHubReadClient, client: httpx.AsyncClient, token: str) -> None:
        self.api = api
        self.client = client
        self.token = token
        self.runs: dict[int, Row] = {}
        self.jobs: dict[tuple[int, int], list[Row]] = {}

    async def _run(self, suite: int) -> Row:
        if suite not in self.runs:
            runs, more = await self.api.page(
                self.client,
                self.token,
                "/actions/runs",
                1,
                key="workflow_runs",
                params={"check_suite_id": suite},
                verify_total=True,
            )
            if more or len(runs) != 1 or number(runs[0]["check_suite_id"]) != suite:
                raise JUnitEvidenceError(
                    "GitHub could not attribute the check suite to one Actions run"
                )
            self.runs[suite] = runs[0]
        return self.runs[suite]

    async def _jobs(self, run: int, attempt: int) -> list[Row]:
        key = (run, attempt)
        if key not in self.jobs:
            jobs: list[Row] = []
            ids: set[int] = set()
            async for job in self.api.pages(
                self.client,
                self.token,
                f"/actions/runs/{run}/attempts/{attempt}/jobs",
                key="jobs",
                verify_total=True,
                verify_boundaries=True,
            ):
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
        return self.jobs[key]

    def _check_id(self, job: Row) -> int:
        prefix = f"{self.api.endpoint}/check-runs/".lower()
        url = string(job["check_run_url"]).lower()
        check_id = url.removeprefix(prefix)
        if url == check_id or not re.fullmatch(r"[1-9][0-9]{0,18}", check_id):
            raise JUnitEvidenceError("GitHub returned an invalid Actions job check link")
        return number(int(check_id))

    async def _job_by_check(self, run: int, attempts: int, check: Row) -> tuple[int, str]:
        """Read the check's own job, then only the attempt it reports.

        An Actions job's id is its check run's id. Reading it directly bounds the requests
        per check, however many times the run was re-run.
        """
        check_id = number(check["id"])
        try:
            job = obj(await self.api.get(self.client, self.token, f"/actions/jobs/{check_id}"))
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
        jobs = await self._jobs(run, attempt)
        listed = [row for row in jobs if number(row["id"]) == check_id]
        if not listed:
            # The direct read found the job, so the listing may yet catch up.
            raise JUnitEvidenceError("The check's Actions job is not listed in its own attempt")
        (row,) = listed
        name = string(row["name"])
        if (
            self._check_id(row) != check_id
            or number(row["run_id"]) != run
            or row["head_sha"] != check["head_sha"]
            or number(row.get("run_attempt", attempt)) != attempt
            or name != string(job["name"])
            or row["status"] != job["status"]
            or row["conclusion"] != job["conclusion"]
        ):
            raise JUnitEvidenceError("GitHub returned inconsistent Actions job evidence")
        if not name or [string(other["name"]) for other in jobs].count(name) != 1:
            raise JUnitFinal("Actions job name is empty or not unique within its attempt")
        return attempt, name

    async def evidence(
        self, check: Row, suite: int, *, passed: bool
    ) -> list[Row] | Literal["pending", "no_report"] | None:
        """Return a report, the state of a missing artifact, or None for ineligibility."""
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
        attempt, job_name = await self._job_by_check(run_id, attempts, check)
        name = f"plotroom-junit-{run_id}-{attempt}-{hashlib.sha256(job_name.encode()).hexdigest()}"
        artifacts, more = await self.api.page(
            self.client,
            self.token,
            f"/actions/runs/{run_id}/artifacts",
            1,
            key="artifacts",
            params={"name": name},
            verify_total=True,
        )
        if more or len(artifacts) > 1:
            raise JUnitEvidenceError("GitHub returned ambiguous JUnit artifacts")
        if not artifacts:
            # A completed job can still belong to a live workflow attempt. The run row
            # describes its latest attempt, and a newer attempt means this one has ended.
            if attempt < attempts or run.get("status") == "completed":
                return "no_report"
            return "pending"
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
        location = await self.api.artifact_location(self.client, self.token, number(artifact["id"]))
        archive = await _download(_download_url(location, self.api.api_url), size)
        if f"sha256:{hashlib.sha256(archive).hexdigest()}" != digest:
            raise JUnitEvidenceError("JUnit artifact digest did not match")
        # The bytes are the uploaded report: a report that cannot be used never becomes usable.
        try:
            return junit_evidence(archive, passed=passed)
        except JUnitEvidenceError as exc:
            raise JUnitFinal(str(exc)) from None
        except ValueError:
            raise JUnitFinal("JUnit report could not be decoded") from None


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
