"""Check runs by commit and workflow attempts on the default branch."""

import asyncio
import logging
import traceback
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import httpx

from plotroom.adapters.github import GitHubHTTPError, GitHubRateLimited, GitHubUnavailable
from plotroom.adapters.github.junit import JUnitCache, JUnitFinal, JUnitReader, JUnitRunStalled
from plotroom.adapters.github.junit_xml import JUnitEvidenceError
from plotroom.adapters.github.kodus_review import parse_review_check
from plotroom.adapters.github.read import (
    GitHubNotFound,
    GitHubPagesShifted,
    GitHubReadClient,
    GitHubShapeError,
    Row,
    number,
    obj,
    rows,
    string,
)
from plotroom.core.events import format_time
from plotroom.core.github_projection import (
    MAIN_CI_WINDOW,
    TIP_FIRST_SEEN,
    TIP_HAS_RUN,
    TIP_UNFINISHED,
    GitHubRecord,
    GitHubResource,
)
from plotroom.core.kodus_review import KODUS_CHECK_FINGERPRINT, KodusReviewPolicy
from plotroom.core.merge_flakes import (
    FAILURES,
    JUNIT_OPEN_STATES,
    has_test_identity,
    is_failure,
    is_rollup_job,
    job_checks_dependencies,
    prior_check_failures,
    same_head_recovery,
)
from plotroom.ports.clock import Clock

log = logging.getLogger(__name__)

MAX_EXCERPT = 500
MAX_FAILURE_HISTORY = 100
JUNIT_MISS_REFRESHES = 4
JUNIT_UNAVAILABLE_REFRESHES = 2
UNFINISHED_JOBS_REFRESHES = 4  # polls a cut-off run's kept job list serves between re-reads
PENDING_WORKFLOW_STATUSES = frozenset(
    {"expected", "in_progress", "pending", "queued", "requested", "waiting"}
)
TEST_PASSED = "plotroom:test-outcome=passed"
PRECEDING_MISSING = "preceding_attempt_missing"  # GitHub answered 404 for the attempt before
JUNIT_IDENTITY = ("app_id", "suite_id")


class JUnitBudgetSpent(Exception):
    """A lookup needs a request and the poll has no lookup left to spend on it."""


@dataclass
class JUnitBudget:
    """Bound optional lookup time and work within a detail poll.

    ``attempts_left`` counts lookups that read GitHub: a lookup spends one at its first
    request, and one answered from what the poll or an earlier poll already read spends none.
    A lookup may use all the time left: each of its reads has its own bound, and a lookup cut
    off by this budget keeps the steps it verified. ``cut_off`` and ``deferred`` count this
    poll's lookups stopped by the budget mid-way and those it left for a later poll.
    """

    attempts_left: int = 8
    seconds_left: float = 8.0
    seconds: float = field(init=False)
    cut_off: int = 0
    deferred: int = 0

    def __post_init__(self) -> None:
        self.seconds = self.seconds_left

    @property
    def exhausted(self) -> bool:
        return self.attempts_left <= 0 or self.seconds_left <= 0

    @property
    def unspent(self) -> bool:
        """No lookup has spent any of this poll's time yet."""
        return self.seconds_left >= self.seconds

    def claim(self) -> float | None:
        """The time a lookup may take, or None when the poll has none left."""
        return self.seconds_left if self.seconds_left > 0 else None

    def charger(self) -> Any:
        """A ``JUnitReader.charge`` for one lookup: its first request spends one attempt, or
        is refused with ``JUnitBudgetSpent`` when none is left."""
        charged = False

        def charge() -> None:
            nonlocal charged
            if charged:
                return
            if self.attempts_left <= 0:
                raise JUnitBudgetSpent
            self.attempts_left -= 1
            charged = True

        return charge


def _status(row: Row) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": number(row["id"]),
        "name": string(row["name"]),
        "status": string(row["status"]),
    }
    if row["conclusion"] is not None:
        fields["conclusion"] = string(row["conclusion"])
    return fields


def _optional_time(value: object) -> float | None:
    """A time that only helps to judge a check; one that cannot be read is left out."""
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if timestamp.utcoffset() is None else timestamp.timestamp()


def _state(fields: Row) -> str:
    return f"{fields['status']}/{fields.get('conclusion', '')}"


def _retain_junit_identity(check: GitHubRecord, cached: GitHubRecord | None, app_slug: Any) -> bool:
    """Keep the identity of an exact check with temporarily incomplete metadata."""
    details = check.details
    if (
        cached is None
        or cached.fields != check.fields
        or details.get("completed_at") is None
        or cached.details.get("junit_eligible") is not True
        or app_slug not in (None, "github-actions")
    ):
        return False
    prior: Row = cached.details.get("junit_prior_identity", cached.details)
    if any(
        key not in prior or details.get(key, prior[key]) != prior[key] for key in JUNIT_IDENTITY
    ):
        return False
    details["junit_prior_identity"] = {key: prior[key] for key in JUNIT_IDENTITY}
    return True


def _carry_final_junit(details: Row, fields: Row, cached: GitHubRecord | None) -> None:
    """Keep a final JUnit result for the same check across refreshes."""
    if cached is None:
        return
    final = cached.details.get("junit_final")
    no_report = cached.details.get("junit_state") == "no_report"
    if not (isinstance(final, str) or no_report):
        return
    completion = details.get("completed_at")
    prior_completion = cached.details.get("completed_at")
    same_completion = completion is not None and completion == prior_completion
    if no_report and (completion is None or prior_completion is None):
        # An exact Actions job has one check ID even if a check-list read omits its time.
        same_completion = True
    prior: Row = cached.details.get("junit_prior_identity", cached.details)
    if (
        cached.fields == fields
        and same_completion
        and all(
            prior.get(key) is not None and details.get(key, prior[key]) == prior[key]
            for key in JUNIT_IDENTITY
        )
    ):
        if no_report:
            details["junit_state"] = "no_report"
            if any(key not in details for key in JUNIT_IDENTITY):
                details["junit_prior_identity"] = {key: prior[key] for key in JUNIT_IDENTITY}
        else:
            details["junit_final"] = final


def _carry_junit_job(details: Row, fields: Row, cached: GitHubRecord | None) -> None:
    """Keep a check's verified job across refreshes. It came from a finished attempt, so no
    later read can change it, and a poll that skips the lookup does not lose it."""
    if cached is None or not isinstance(job := cached.details.get("junit_job"), dict):
        return
    completion = details.get("completed_at")
    prior_completion = cached.details.get("completed_at")
    prior: Row = cached.details.get("junit_prior_identity", cached.details)
    if (
        cached.fields == fields
        and (completion is None or prior_completion is None or completion == prior_completion)
        and all(
            prior.get(key) is not None and details.get(key, prior[key]) == prior[key]
            for key in JUNIT_IDENTITY
        )
    ):
        details["junit_job"] = job
        if any(key not in details for key in JUNIT_IDENTITY):
            # A poll without the suite keeps the identity, so the next one can carry the job.
            details["junit_prior_identity"] = {key: prior[key] for key in JUNIT_IDENTITY}


def _sibling_job(
    reader: JUnitReader, details: Row, fields: Row, cached: GitHubRecord | None
) -> None:
    """Take a check's job from an attempt list already read, at no request. A check whose own
    read was refused, now or before its cooldown ended, is left to that read: the list must not
    stand in for it."""
    if not (
        "junit_job" in details
        or "junit_failure" in details
        or (cached is not None and "junit_failure" in cached.details)
        or details.get("junit_evidence")
        or details.get("junit_state") in ("no_report", "unreadable")
    ) and (job := reader.known_job(fields, details["suite_id"])):
        details["junit_job"] = job


def _settle_from_run(
    reader: JUnitReader, check: GitHubRecord, evidence: str, *, passed: bool
) -> None:
    """Give a check whose JUnit read is still open ``no_report`` when its run is known to hold
    no report (``JUnitReader.known_no_report``), as its own lookup would have."""
    details = check.details
    suite = details.get("suite_id")
    if (
        details.get("junit_state") not in JUNIT_OPEN_STATES
        or details.get("junit_evidence")
        or type(suite) is not int
        or not reader.known_no_report(check.fields, suite, details.get("completed_at"))
    ):
        return
    for key in (
        "junit_failure",
        "junit_unavailable_remaining",
        "junit_miss_remaining",
        "junit_deferred_polls",
    ):
        details.pop(key, None)
    details["junit_state"] = "no_report"
    if passed and "annotation_count" in details:
        details.setdefault(evidence, [])  # the annotations read; an open read had set them aside


def _junit_waiting_polls(cached: GitHubRecord | None) -> int:
    value = cached.details.get("junit_deferred_polls") if cached is not None else None
    return value if type(value) is int and value > 0 else 0


def _junit_visit_order(cached: GitHubRecord | None) -> tuple[int, int]:
    state = cached.details.get("junit_state") if cached is not None else None
    tier = {"deferred": 0, "retry_deferred": 1}.get(state, 2) if isinstance(state, str) else 2
    return tier, -_junit_waiting_polls(cached)


def _retain_actions_jobs(junit: JUnitReader, checks: list[GitHubRecord]) -> None:
    """Project job evidence from the attempt lists fetched for JUnit."""
    by_link = {f"{junit.api.endpoint}/check-runs/{check.key}".lower(): check for check in checks}
    for (run, attempt), jobs in sorted(junit.jobs.items(), reverse=True):
        failures = [
            job
            for job in jobs
            if isinstance(conclusion := job.get("conclusion"), str) and conclusion in FAILURES
        ]
        for job in failures:
            link = job.get("check_run_url")
            check = by_link.get(link.lower()) if isinstance(link, str) else None
            if check is None or not is_failure(check):
                continue
            suite = check.details.get("suite_id")
            if (
                type(suite) is not int
                or junit.runs.get(suite, {}).get("id") != run
                or job.get("run_id") != run
                or job.get("run_attempt", attempt) != attempt
                or job.get("head_sha") != check.fields["head_sha"]
                or any(job.get(key) != check.fields.get(key) for key in ("status", "conclusion"))
            ):
                continue
            try:
                steps = rows(job.get("steps"))
            except ValueError:
                steps = None
            runner = job.get("runner_id")
            dependency_check = job_checks_dependencies(steps or [])
            start = _optional_time(job.get("started_at"))
            details: Row = {
                "run_id": run,
                "attempt": attempt,
                "started_at": start,
                "completed_at": _optional_time(job.get("completed_at")),
                "runner_id": runner if type(runner) is int and runner > 0 else None,
                "checks_dependencies": dependency_check,
            }
            if start is not None and is_rollup_job(check.fields["name"], dependency_check):
                # The API omits dependency edges. Every failed predecessor must be
                # accounted for before a generic roll-up can be left out.
                preceding: list[str | None] = []
                for other in failures:
                    end = _optional_time(other.get("completed_at"))
                    if other is job or (end is not None and end > start):
                        continue
                    url = other.get("check_run_url")
                    peer = by_link.get(url.lower()) if isinstance(url, str) else None
                    preceding.append(peer.key if peer is not None and end is not None else None)
                details["preceding_failures"] = preceding
            check.details["actions_job"] = details
    # A failed check whose attempt was not listed gets what its own job read says. With no list
    # of the attempt's other jobs, no predecessor is known, so it is never left out as a roll-up.
    for check in checks:
        job = junit.direct.get(int(check.key))
        if job is None or "actions_job" in check.details or not is_failure(check):
            continue
        suite = check.details.get("suite_id")
        run = job.get("run_id")
        if (
            type(suite) is not int
            or junit.runs.get(suite, {}).get("id") != run
            or job.get("head_sha") != check.fields["head_sha"]
            or any(job.get(key) != check.fields.get(key) for key in ("status", "conclusion"))
        ):
            continue
        try:
            steps = rows(job.get("steps"))
        except ValueError:
            steps = None
        runner = job.get("runner_id")
        check.details["actions_job"] = {
            "run_id": run,
            "attempt": job.get("run_attempt"),
            "started_at": _optional_time(job.get("started_at")),
            "completed_at": _optional_time(job.get("completed_at")),
            "runner_id": runner if type(runner) is int and runner > 0 else None,
            "checks_dependencies": job_checks_dependencies(steps or []),
        }


async def fetch_checks(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    sha: str,
    previous: GitHubResource | None = None,
    *,
    include_junit: bool = True,
    recovery_check_ids: Collection[int] = (),
    junit_budget: JUnitBudget | None = None,
    allow_junit_lookup: bool = True,
    kodus_review: KodusReviewPolicy | None = None,
    junit_cache: JUnitCache | None = None,
    now: datetime | None = None,
    junit_cooldowns: bool = True,
) -> GitHubResource:
    """Read a head's check runs and, within ``junit_budget``, their JUnit reports.

    ``now`` is when the poll began, which judges a stalled run (``JUnitRunStalled``).
    ``junit_cooldowns`` False reads a check whose last lookup missed or failed without waiting
    out its cooldown, for a caller that rations its visits to the head already.
    """
    checks: list[GitHubRecord] = []
    history: Row = dict(previous.attributes.get("prior_failures", {})) if previous else {}
    junit = JUnitReader(api, client, token, junit_cache, now=now) if include_junit else None
    junit_pending: list[tuple[GitHubRecord, GitHubRecord | None, str, bool, bool]] = []
    prior = (
        {record.fields["id"]: record for record in previous.records} if previous is not None else {}
    )
    async for row in api.pages(
        client,
        token,
        f"/commits/{quote(sha, safe='')}/check-runs",
        key="check_runs",
        params={"filter": "all"},
        verify_total=True,
    ):
        fields: Row = {**_status(row), "head_sha": sha}
        if row.get("head_sha", sha) != sha:
            raise GitHubShapeError("GitHub returned a check for a different head")
        pulls = [number(pull["number"]) for pull in rows(row.get("pull_requests", []))]
        details: Row = {"pull_numbers": pulls}
        if row.get("html_url"):
            details["run_url"] = string(row["html_url"])
        app = obj(row["app"]) if row.get("app") is not None else None
        app_slug = app.get("slug") if app is not None else None
        if app is not None and app.get("id") is not None:
            details["app_id"] = number(app["id"])
        suite = obj(row["check_suite"]) if row.get("check_suite") is not None else None
        if suite is not None and suite.get("id") is not None:
            details["suite_id"] = number(suite["id"])
        if row.get("completed_at") is not None:
            timestamp = datetime.fromisoformat(string(row["completed_at"]))
            if timestamp.utcoffset() is None:
                raise GitHubShapeError("check completion time has no offset")
            details["completed_at"] = timestamp.timestamp()
        if (started := _optional_time(row.get("started_at"))) is not None:
            details["started_at"] = started
        if kodus_review is not None and (review := parse_review_check(row, kodus_review)):
            details[KODUS_CHECK_FINGERPRINT] = review.fingerprint
        check = GitHubRecord(
            str(fields["id"]), "check_run", fields, details=details, fact=_state(fields)
        )
        passed = fields["status"] == "completed" and fields.get("conclusion") == "success"
        if is_failure(check) or passed:
            cached = prior.get(fields["id"])
            prior_failure = history.get(check.key)
            if (
                prior_failure is not None
                and prior_failure["fields"] == fields
                and prior_failure["details"].get("completed_at") == details.get("completed_at")
                and "actions_job" in prior_failure["details"]
            ):
                details["actions_job"] = prior_failure["details"]["actions_job"]
            if app_slug in (None, "github-actions"):
                _carry_final_junit(details, fields, cached)
                _carry_junit_job(details, fields, cached)
            completion = details.get("completed_at")
            prior_completion = cached.details.get("completed_at") if cached is not None else None
            same_completion = completion == prior_completion
            was_open = (
                cached is not None
                and cached.fields == fields
                and (same_completion or completion is None or prior_completion is None)
                and (
                    cached.details.get("junit_state") in JUNIT_OPEN_STATES
                    or "junit_miss_remaining" in cached.details
                )
            )
            if not (same_completion or was_open):
                cached = None
            evidence = "passed_tests" if passed else "annotations"
            actions_check = junit is not None and app_slug == "github-actions"
            has_junit_metadata = (
                actions_check
                and all(key in details for key in JUNIT_IDENTITY)
                and row.get("head_sha") == sha
            )
            prior_junit_identity = (
                junit is not None
                and not has_junit_metadata
                and _retain_junit_identity(check, cached, app_slug)
            )
            if has_junit_metadata or prior_junit_identity:
                details["junit_eligible"] = True
            if previous is not None and not previous.complete:
                # Keep the exact check's lookup state across a list failure. Annotation
                # reuse and retry cooldowns still require a complete previous result.
                cached = None
            output = row.get("output")
            count = obj(output).get("annotations_count") if isinstance(output, dict) else None
            # A known zero is an evidence result. An unavailable, malformed or
            # truncated annotation read leaves the field unset and cannot fall back.
            if type(count) is int and 0 <= count <= 300:
                if (
                    cached
                    and same_completion
                    and cached.details.get("annotation_count") == count
                    and not cached.details.get("junit_evidence")
                    and not prior_junit_identity
                    and (
                        evidence in cached.details
                        or (
                            passed
                            and has_junit_metadata
                            and completion is not None
                            and cached.fields == fields
                            and "junit_prior_identity" not in cached.details
                            and all(
                                cached.details.get(key) == details[key] for key in JUNIT_IDENTITY
                            )
                            and cached.details.get("junit_state")
                            in (*JUNIT_OPEN_STATES, "unreadable")
                        )
                    )
                ):
                    # The count proves the read completed even if JUnit hid an empty pass set.
                    details[evidence] = cached.details.get(evidence, [])
                else:
                    try:
                        details[evidence] = await _annotations(
                            api, client, token, fields["id"], count, passed=passed
                        )
                    except GitHubRateLimited:
                        raise
                    except GitHubUnavailable, httpx.RequestError, KeyError, ValueError, TypeError:
                        # The check verdict is readable even if its evidence was unavailable.
                        pass
                if evidence in details:
                    details["annotation_count"] = count
            if passed and (has_junit_metadata or prior_junit_identity):
                can_read = has_junit_metadata and evidence in details
                junit_pending.append((check, cached, evidence, passed, can_read))
            elif not passed and (actions_check or prior_junit_identity):
                if evidence in details:
                    if not any(
                        has_test_identity(entry["path"], entry["test_id"])
                        for entry in details[evidence]
                    ):
                        junit_pending.append((check, cached, evidence, False, has_junit_metadata))
                elif was_open:
                    # An annotation gap cannot take an outstanding report off the queue.
                    junit_pending.append((check, cached, evidence, False, False))
        checks.append(check)
    if len({check.key for check in checks}) != len(checks):
        # Runs are listed newest first, so one created between page reads pushes the last run of
        # a page onto the next. (Re-reading each page would not tell this from a run that only
        # changed status while CI runs.)
        raise GitHubPagesShifted
    if junit_pending and junit is not None:
        budget = junit_budget if junit_budget is not None else JUnitBudget()
        failures = [
            *(prior_check_failures(previous) if previous is not None else ()),
            *(check for check in checks if is_failure(check)),
        ]
        # Give waiting first reads and retries a turn before newly expired cooldowns.
        junit_pending.sort(key=lambda entry: _junit_visit_order(entry[1]))
        read: list[tuple[GitHubRecord, GitHubRecord | None, str, bool]] = []
        for check, cached, evidence, passed, can_read in junit_pending:
            if check.details.get("junit_state") == "no_report":
                continue
            if (
                not passed
                or check.fields["id"] in recovery_check_ids
                or any(same_head_recovery(failure, check) for failure in failures)
            ):
                if isinstance(final := check.details.get("junit_final"), str):
                    _final_junit(check.details, evidence, final, passed=passed)
                    continue
                if not can_read:
                    cause = "the check's app, suite, head or annotations could not be read"
                    _say_failure(check, cached, cause)
                    _unverified_junit(check.details, evidence, passed=passed, state="unavailable")
                    continue
                await _read_junit(
                    junit,
                    budget,
                    check,
                    cached,
                    evidence,
                    passed=passed,
                    allow_lookup=allow_junit_lookup,
                    cooldowns=junit_cooldowns,
                )
                read.append((check, cached, evidence, passed))
        for check, cached, evidence, passed in read:
            # A run's whole answer, learned by any check's lookup, settles the run's checks that
            # waited, sat out a cooldown, or came before that lookup, at no request of theirs.
            _settle_from_run(junit, check, evidence, passed=passed)
            # An attempt's job list costs one read for all its checks: a check this poll could
            # not reach keeps its job from a list another check's lookup already verified.
            _sibling_job(junit, check.details, check.fields, cached)
        _retain_actions_jobs(junit, checks)
    for check in checks:
        if is_failure(check):
            # On a failed evidence read, replace the old occurrence with the incomplete
            # observation. Only a complete current list may use this history.
            history[check.key] = {"fields": check.fields, "details": check.details}
    history = dict(
        sorted(history.items(), key=lambda item: item[1]["fields"]["id"])[-MAX_FAILURE_HISTORY:]
    )
    return GitHubResource(tuple(checks), attributes={"prior_failures": history})


async def _read_junit(
    reader: JUnitReader,
    budget: JUnitBudget,
    check: GitHubRecord,
    cached: GitHubRecord | None,
    evidence: str,
    *,
    passed: bool,
    allow_lookup: bool,
    cooldowns: bool = True,
) -> None:
    details = check.details
    pass_annotations: list[Row] = details[evidence] if passed else []
    previously_attempted = False
    if (
        cached is not None
        and cached.fields == check.fields
        and (
            details.get("completed_at") is not None
            or cached.details.get("junit_state") == "pending"
        )
        and all(
            cached.details.get(key) == details[key]
            for key in ("app_id", "suite_id", "annotation_count")
        )
    ):
        if (
            cached.details.get("junit_evidence") is True
            and evidence in cached.details
            and cached.details.get("junit_pass_annotations", []) == pass_annotations
        ):
            details[evidence] = cached.details[evidence]
            details["junit_evidence"] = True
            if pass_annotations:
                details["junit_pass_annotations"] = pass_annotations
            return
        # A legacy miss with no state is due for a fresh read so it can be classified.
        pending = cached.details.get("junit_state") == "pending"
        miss_key = "junit_miss_remaining" if pending else "junit_ineligible_remaining"
        remaining = cached.details.get(miss_key)
        # A check found ineligible keeps its cooldown even on a rationed read: it has no report
        # to wait for, and reading it each visit would keep its head's other checks waiting.
        if (
            (cooldowns or not pending)
            and type(remaining) is int
            and 0 < remaining <= JUNIT_MISS_REFRESHES
        ):
            details[miss_key] = remaining - 1
            if pending:
                details["junit_state"] = "pending"
            return
        remaining = cached.details.get("junit_unavailable_remaining")
        if cooldowns and type(remaining) is int and 0 < remaining <= JUNIT_UNAVAILABLE_REFRESHES:
            details["junit_unavailable_remaining"] = remaining - 1
            _keep_failure_cause(details, cached)
            _unverified_junit(details, evidence, passed=passed, state="unavailable")
            return
        previously_attempted = (
            cached.details.get("junit_evidence") is True
            or "junit_miss_remaining" in cached.details
            or "junit_ineligible_remaining" in cached.details
            or "junit_unavailable_remaining" in cached.details
            or cached.details.get("junit_state") == "retry_deferred"
        )
    timeout = budget.claim() if allow_lookup else None

    def defer() -> None:
        budget.deferred += 1
        state = "retry_deferred" if previously_attempted else "deferred"
        details["junit_deferred_polls"] = _junit_waiting_polls(cached) + 1
        _keep_failure_cause(details, cached)
        _unverified_junit(details, evidence, passed=passed, state=state)

    if timeout is None:
        defer()
        return
    clock = asyncio.get_running_loop().time
    start = clock()
    whole_poll = budget.unspent
    _sibling_job(reader, details, check.fields, cached)
    known = "junit_job" in details
    held = check.fields["id"] in reader.cache.job_reads
    scope = asyncio.timeout(timeout)
    reader.charge = budget.charger()
    try:
        try:
            async with scope:
                report = await reader.evidence(
                    check.fields,
                    details["suite_id"],
                    passed=passed,
                    job=details.get("junit_job"),
                    completed_at=details.get("completed_at"),
                )
        finally:
            reader.charge = lambda: None
            if (job := reader.attributed.get(check.fields["id"])) is not None:
                details["junit_job"] = job
    except GitHubRateLimited:
        raise
    except JUnitBudgetSpent:
        # Refused at its first request: nothing was read, so it waits like a lookup the budget
        # never started.
        defer()
        return
    except TimeoutError as exc:
        # A job read counts as kept only where the next poll will find it.
        kept = (not known and "junit_job" in details) or (
            reader.shared and not held and check.fields["id"] in reader.cache.job_reads
        )
        if scope.expired() and (not whole_poll or kept):
            # Cut off by the poll's budget, not by a slow read: what it verified is kept, and
            # it goes on next poll. A lookup that had the whole poll and kept nothing is a
            # failure, so a read that never fits cannot wait in silence.
            budget.cut_off += 1
            details["junit_deferred_polls"] = _junit_waiting_polls(cached) + 1
            _keep_failure_cause(details, cached)
            _unverified_junit(details, evidence, passed=passed, state="retry_deferred")
            return
        _say_failure(check, cached, _lookup_failure(exc))
        details["junit_unavailable_remaining"] = JUNIT_UNAVAILABLE_REFRESHES
        _unverified_junit(details, evidence, passed=passed, state="unavailable")
        return
    except JUnitFinal as exc:
        cause = _lookup_failure(exc)
        # A stalled run's cause is every one of its checks': it is said once a poll.
        _say_failure(
            check, cached, cause, once=reader.said if isinstance(exc, JUnitRunStalled) else None
        )
        _final_junit(details, evidence, cause, passed=passed)
        return
    except (
        GitHubUnavailable,
        httpx.RequestError,
        httpx.InvalidURL,
        KeyError,
        ValueError,
        TypeError,
    ) as exc:
        _say_failure(check, cached, _lookup_failure(exc))
        details["junit_unavailable_remaining"] = JUNIT_UNAVAILABLE_REFRESHES
        _unverified_junit(details, evidence, passed=passed, state="unavailable")
        return
    finally:
        budget.seconds_left -= clock() - start
    if report is None:
        details["junit_ineligible_remaining"] = JUNIT_MISS_REFRESHES
    elif isinstance(report, str):
        details["junit_state"] = report
        if report == "pending":
            # Recheck after a few polls so a late upload still becomes evidence.
            details["junit_miss_remaining"] = JUNIT_MISS_REFRESHES
    else:
        details[evidence] = _merged_passes(pass_annotations, report) if passed else report
        details["junit_evidence"] = True
        if pass_annotations:
            details["junit_pass_annotations"] = pass_annotations


def _lookup_failure(exc: Exception) -> str:
    """What may be said of a failed lookup: its class, where it was raised and, for a message of
    our own or an HTTP read's status and path, that too. Never other text, which can quote
    provider data or a signed download location."""
    said = [type(exc).__name__]
    if isinstance(exc, GitHubHTTPError):
        said.append(f"HTTP {exc.status} {exc.endpoint}")
    elif isinstance(exc, GitHubUnavailable | JUnitEvidenceError):
        said.append(str(exc))
    if frames := traceback.extract_tb(exc.__traceback__):
        said.append(f"at {Path(frames[-1].filename).name}:{frames[-1].lineno}")
    return ", ".join(said)


def _say_failure(
    check: GitHubRecord, cached: GitHubRecord | None, cause: str, *, once: set[str] | None = None
) -> None:
    """Keep why a check's JUnit could not be read. A standing cause is logged once: the row keeps
    it between the retries. A cause in ``once`` was already said this poll for another check."""
    if (cached is None or cached.details.get("junit_failure") != cause) and (
        once is None or cause not in once
    ):
        log.warning(
            "JUnit lookup failed: check %s, head %s, %s",
            check.fields["id"],
            check.fields["head_sha"],
            cause,
            extra={"check_id": check.fields["id"], "cause": cause},
        )
    if once is not None:
        once.add(cause)
    check.details["junit_failure"] = cause


def _keep_failure_cause(details: Row, cached: GitHubRecord | None) -> None:
    if cached is not None and "junit_failure" in cached.details:
        details["junit_failure"] = cached.details["junit_failure"]


def _final_junit(details: Row, evidence: str, cause: str, *, passed: bool) -> None:
    """A final refusal: no later read can change it, so it is neither read nor said again."""
    details["junit_final"] = cause
    details["junit_failure"] = cause
    _unverified_junit(details, evidence, passed=passed, state="unreadable")


def _unverified_junit(details: Row, evidence: str, *, passed: bool, state: str) -> None:
    # What GitHub's annotations already said stands; the state says the report may add to it.
    # Only an empty pass set is dropped: unread JUnit cannot establish that nothing passed.
    details["junit_state"] = state
    if passed and not details.get(evidence):
        details.pop(evidence, None)


def _merged_passes(annotations: list[Row], report: list[Row]) -> list[Row]:
    by_identity: dict[tuple[str, str], Row] = {}
    for entry in [*annotations, *report]:
        path, test_id = entry["path"], entry["test_id"]
        if has_test_identity(path, test_id):
            by_identity.setdefault((path, test_id), entry)
    return list(by_identity.values())


async def _annotations(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    check_id: int,
    count: int,
    *,
    passed: bool,
) -> list[Row]:
    if not count:
        return []
    annotations = [
        row async for row in api.pages(client, token, f"/check-runs/{check_id}/annotations")
    ]
    if len(annotations) != count:
        raise ValueError("incomplete check run annotations")
    evidence: list[Row] = []
    for row in annotations:
        level = string(row["annotation_level"])
        expected = (
            level == "notice" and row.get("message") == TEST_PASSED
            if passed
            else level == "failure"
        )
        if expected:
            entry = {
                "path": string(row["path"]),
                "test_id": string(row["title"]) if row.get("title") else "",
            }
            if not passed:
                entry["excerpt"] = string(row["message"])[:MAX_EXCERPT]
            evidence.append(entry)
    return evidence


def comparison_paths(files: Any) -> set[str]:
    paths: set[str] = set()
    for row in rows(files):
        paths.add(string(row["filename"]))
        if "previous_filename" in row:
            paths.add(string(row["previous_filename"]))
        elif row["status"] == "renamed":
            raise ValueError("missing previous path in commit comparison")
    if "" in paths:
        raise ValueError("empty path in commit comparison")
    return paths


async def fetch_comparison(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, base: str, head: str
) -> GitHubResource:
    # Comparisons cap their file list at 300. An exact-cap result cannot prove absence.
    # Bound the work for intervening commits and inspect each to catch reverted edits.
    pair = f"{quote(base, safe='')}...{quote(head, safe='')}"
    result = obj(await api.get(client, token, f"/compare/{pair}", {"page": 1, "per_page": 10}))
    commits = rows(result["commits"])
    if (
        result["status"] != "ahead"
        or obj(result["base_commit"])["sha"] != base
        or obj(result["merge_base_commit"])["sha"] != base
        or not 1 <= len(commits) <= 10
        or result["total_commits"] != len(commits)
        or commits[-1]["sha"] != head
        or len(result["files"]) >= 300
    ):
        return GitHubResource((), complete=False)
    paths = comparison_paths(result["files"])
    if len(commits) > 1:
        for commit in commits:
            sha = string(commit["sha"])
            files: list[Row] = []
            async for file in api.pages(
                client,
                token,
                f"/commits/{quote(sha, safe='')}",
                key="files",
                verify_terminal=True,
            ):
                files.append(file)
                if len(files) >= 300:
                    return GitHubResource((), complete=False)
            paths.update(comparison_paths(files))
    return GitHubResource((), attributes={"paths": sorted(paths)})


async def fetch_main(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    image_jobs: tuple[str, ...],
    previous: GitHubResource | None,
    *,
    tip_clock: Clock | None = None,
    previous_ci: GitHubResource | None = None,
) -> GitHubResource:
    branch, sha = await fetch_default_branch_head(api, client, token)
    tip_seen_at = format_time(tip_clock.now()) if tip_clock is not None else None
    old = (
        {row.key: row for row in previous.records}
        if previous and previous.attributes.get("branch") == branch
        else {}
    )
    runs: dict[str, GitHubRecord] = {}
    async for row in api.pages(
        client, token, "/actions/runs", key="workflow_runs", params={"branch": branch}, recent=True
    ):
        fields = _status(row)
        attempt = number(row["run_attempt"])
        run_id = fields["id"]
        key = f"{run_id}/{attempt}"
        cached = old.get(key)
        main_branch_run = _main_run_attribution(row, api.repository.lower(), branch) is True
        if (
            cached is not None
            and fields["status"] == "completed"
            and cached.fact == _state(fields)
            and cached.details.get("workflow_id") == row.get("workflow_id")
            and cached.details.get("main_branch_run") is main_branch_run
        ):
            runs[key] = cached
        else:
            runs[key] = await _workflow_run(api, client, token, row, main_branch_run)
        if cached is not None and cached.details.get(PRECEDING_MISSING):
            runs[key] = _without_preceding(runs[key])
        for wanted in _attempts_to_read(runs[key], old):
            preceding = f"{run_id}/{wanted}"
            try:
                earlier = obj(
                    await api.get(client, token, f"/actions/runs/{run_id}/attempts/{wanted}")
                )
            except GitHubNotFound:
                # GitHub no longer has it: drop what was held of it, and stop asking.
                old.pop(preceding, None)
                if wanted == attempt - 1:
                    runs[key] = _without_preceding(runs[key])
                continue
            if number(earlier["id"]) != run_id or number(earlier["run_attempt"]) != wanted:
                raise ValueError("GitHub returned a different workflow attempt")
            earlier_on_main = _main_run_attribution(earlier, api.repository.lower(), branch)
            runs[preceding] = await _workflow_run(
                api, client, token, earlier, earlier_on_main is True
            )
    # A rerun replaces the provider's list row for the previous attempt. Keep a bounded
    # recent history so a pending rerun cannot erase the previous completed verdict.
    merged = sorted(
        {**old, **runs}.values(),
        key=lambda run: (run.details["created_at"], run.fields["id"], run.fields["attempt"]),
        reverse=True,
    )
    projected = tuple(
        replace(
            run,
            details={
                **run.details,
                "image_jobs": [job for job in run.fields["jobs"] if job["name"] in image_jobs],
            },
        )
        for run in merged[:100]
    )
    attributes: Row = {"branch": branch, "head_sha": sha}
    if tip_seen_at is not None:
        attributes[TIP_FIRST_SEEN] = _tip_first_seen(
            branch, sha, tip_seen_at, previous, previous_ci
        )
    return GitHubResource(projected, attributes=attributes)


def _without_preceding(run: GitHubRecord) -> GitHubRecord:
    return replace(run, details={**run.details, PRECEDING_MISSING: True})


def _attempts_to_read(current: GitHubRecord, old: Mapping[str, GitHubRecord]) -> list[int]:
    """The earlier attempts of a listed run to read now.

    The run list shows only a run's last attempt, so an attempt held unfinished is read until it
    has finished. The one before the last is also read, once, while the last is unfinished, or
    when a rerun on the default branch passed: a failure then passed that no poll may have seen.
    """
    run_id, attempt = current.fields["id"], current.fields["attempt"]
    wanted: list[int] = []
    for earlier in range(1, attempt):
        known = old.get(f"{run_id}/{earlier}")
        if known is not None:
            if known.fields["status"] != "completed":
                wanted.append(earlier)
        elif (
            earlier == attempt - 1
            and not current.details.get(PRECEDING_MISSING)
            and (
                current.fields["status"] != "completed"
                or (
                    current.fields.get("conclusion") == "success"
                    and current.details.get("main_branch_run") is True
                )
            )
        ):
            wanted.append(earlier)
    return wanted


async def _workflow_run(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, row: Row, main_branch_run: bool
) -> GitHubRecord:
    jobs = await _workflow_jobs(api, client, token, number(row["id"]), number(row["run_attempt"]))
    record = _workflow_record(row, jobs)
    return replace(record, details={**record.details, "main_branch_run": main_branch_run})


async def fetch_default_branch_head(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str
) -> tuple[str, str]:
    metadata = obj(await api.get(client, token, ""))
    branch = string(metadata["default_branch"])
    branch_tip = obj(await api.get(client, token, f"/branches/{quote(branch, safe='')}"))
    return branch, string(obj(branch_tip["commit"])["sha"])


def _tip_first_seen(branch: str, sha: str, observed_at: str, *prior: GitHubResource | None) -> str:
    """Use the latest tip change known to either reader, including during a failed lookup."""
    latest_at = ""
    latest_tip = None
    for resource in prior:
        if resource is None:
            continue
        seen = resource.attributes.get(TIP_FIRST_SEEN)
        if isinstance(seen, str) and seen >= latest_at:
            latest_at = seen
            latest_tip = (resource.attributes.get("branch"), resource.attributes.get("head_sha"))
    return latest_at if latest_tip == (branch, sha) else observed_at


async def fetch_main_ci(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    workflow: str,
    previous: GitHubResource | None,
    main: GitHubResource | None,
    *,
    tip_clock: Clock | None = None,
) -> GitHubResource:
    """The configured workflow's completed history on the default branch.

    A gate that waits for the tip supplies ``tip_clock``. The CI read's age starts before it
    contacts GitHub. The grace period starts when the SHA is known. One more request establishes
    whether the tip has a run and names any unfinished runs.
    """
    read_at = format_time(tip_clock.now()) if tip_clock is not None else ""
    branch, sha = (
        (main.attributes["branch"], main.attributes["head_sha"])
        if main is not None and main.complete
        else await fetch_default_branch_head(api, client, token)
    )
    if not branch or not sha:
        raise ValueError("GitHub returned an invalid default branch")
    tip_seen_at = format_time(tip_clock.now()) if tip_clock is not None else None
    repository = api.repository.lower()
    old = (
        {row.key: row for row in previous.records}
        if previous is not None
        and previous.complete
        and previous.attributes.get("branch") == branch
        and previous.attributes.get("workflow") == workflow
        else {}
    )
    records: dict[str, GitHubRecord] = {}
    workflow_ids: set[int] = set()
    seen_runs: set[int] = set()
    async for row in api.pages(
        client,
        token,
        f"/actions/workflows/{quote(workflow, safe='')}/runs",
        key="workflow_runs",
        params={"branch": branch},
        verify_total=True,
    ):
        record = _configured_run(row, repository, branch)
        if record is None:
            continue
        run_id, attempt = number(row["id"]), number(row["run_attempt"])
        workflow_id = number(row["workflow_id"])
        workflow_ids.add(workflow_id)
        if (
            run_id in seen_runs
            or len(workflow_ids) != 1
            or (workflow.isdecimal() and int(workflow) != workflow_id)
        ):
            raise ValueError("GitHub returned inconsistent workflow evidence")
        seen_runs.add(run_id)
        if record.fields["status"] != "completed":
            if attempt == 1:
                continue
            # The list replaces a run's last attempt as soon as its rerun is queued.
            # Recover the prior completed attempt before considering any older run.
            attempt -= 1
            earlier = old.get(f"{run_id}/{attempt}")
            if not _same_completed_attempt(earlier, record, attempt):
                prior = obj(
                    await api.get(client, token, f"/actions/runs/{run_id}/attempts/{attempt}")
                )
                earlier = _configured_run(prior, repository, branch)
            if earlier is None or not _same_completed_attempt(earlier, record, attempt):
                raise ValueError("GitHub could not establish the prior completed workflow attempt")
            record = earlier
        key = record.key
        conclusion = record.fields["conclusion"]
        if conclusion in {"success", "startup_failure"}:
            records[key] = record
            break
        cached = old.get(key)
        # A canceled run says something about main only while it is the tip's.
        canceled_tip = conclusion == "cancelled" and record.fields["head_sha"] == sha
        kept = (
            cached
            if cached is not None
            and cached.fact == record.fact
            and _same_completed_attempt(cached, record, attempt)
            and cached.details.get("jobs_complete") is True
            else None
        )
        if kept is not None and not (canceled_tip and _unfinished(kept)):
            record = kept
        elif kept is not None and (wait := _reread_wait(kept)):
            record = _waiting(kept, wait - 1)
        elif canceled_tip or conclusion not in {"cancelled", "skipped"}:
            try:
                jobs = await _workflow_jobs(api, client, token, run_id, attempt, verify_total=True)
            except GitHubRateLimited:
                raise
            except GitHubUnavailable, httpx.RequestError, KeyError, TypeError, ValueError:
                # A cut-off run's earlier list still says what had failed.
                record = (
                    _waiting(kept, UNFINISHED_JOBS_REFRESHES)
                    if kept is not None
                    else replace(record, details={**record.details, "jobs_complete": False})
                )
            else:
                record = replace(
                    record,
                    fields={**record.fields, "jobs": jobs},
                    details={**record.details, "jobs_complete": True},
                )
                # The first re-read follows at once; a job still unfinished then can wait.
                if kept is not None and canceled_tip and _unfinished(record):
                    record = _waiting(record, UNFINISHED_JOBS_REFRESHES)
        records[key] = record
        if len(records) == MAIN_CI_WINDOW:
            break
    attributes: Row = {"branch": branch, "head_sha": sha, "workflow": workflow}
    if tip_seen_at is not None:
        has_run, unfinished = await _tip_runs(api, client, token, workflow, branch, sha)
        attributes.update(
            {
                TIP_HAS_RUN: has_run,
                TIP_UNFINISHED: unfinished,
                TIP_FIRST_SEEN: _tip_first_seen(branch, sha, tip_seen_at, previous, main),
            }
        )
    return GitHubResource(tuple(records.values()), attributes=attributes, as_of=read_at)


async def _tip_runs(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    workflow: str,
    branch: str,
    sha: str,
) -> tuple[bool, list[int]]:
    """Whether the tip has a run of this workflow and which runs are unfinished.

    Asked for by the tip's commit: the history above ends at the newest success, and a run of the
    tip can be listed behind runs of other commits, as when the branch returns to a built commit.
    An unfinished run whose origin cannot be established also holds the gate.
    """
    has_run = False
    unfinished: list[int] = []
    async for row in api.pages(
        client,
        token,
        f"/actions/workflows/{quote(workflow, safe='')}/runs",
        key="workflow_runs",
        params={"branch": branch, "head_sha": sha},
        verify_total=True,
    ):
        if string(row["head_sha"]) != sha:
            raise ValueError("GitHub returned a run for a different head")
        attribution = _main_run_attribution(row, api.repository.lower(), branch)
        if attribution is False:
            continue
        if string(row["status"]) != "completed":
            unfinished.append(number(row["id"]))
        has_run = has_run or attribution is True
    return has_run, unfinished


def _main_run_attribution(row: Row, repository: str, branch: str) -> bool | None:
    event = row.get("event")
    if isinstance(event, str) and (event.startswith("pull_request") or event == "merge_group"):
        return False
    observed_branch = row.get("head_branch")
    if isinstance(observed_branch, str) and observed_branch and observed_branch != branch:
        return False
    repositories: list[str | None] = []
    for key in ("repository", "head_repository"):
        value = row.get(key)
        name = obj(value).get("full_name") if isinstance(value, dict) else None
        repositories.append(name.lower() if isinstance(name, str) and name else None)
    if any(name is not None and name != repository for name in repositories):
        return False
    if (
        not isinstance(event, str)
        or not event.isascii()
        or not event.isidentifier()
        or event != event.lower()
        or observed_branch != branch
        or None in repositories
    ):
        return None
    return True


def _configured_run(row: Row, repository: str, branch: str) -> GitHubRecord | None:
    attribution = _main_run_attribution(row, repository, branch)
    if attribution is False:
        return None
    if attribution is None or not string(row["head_sha"]):
        raise ValueError("GitHub could not establish the workflow run's repository and trigger")
    status, conclusion = string(row["status"]), row["conclusion"]
    if not (
        isinstance(conclusion, str) and bool(conclusion)
        if status == "completed"
        else status in PENDING_WORKFLOW_STATUSES and conclusion is None
    ):
        raise ValueError("GitHub returned invalid workflow attempt status")
    record = _workflow_record(row, [])
    return replace(
        record,
        details={
            **record.details,
            "repository": repository,
            "event": row["event"],
            "main_branch_run": True,
        },
    )


def _unfinished(run: GitHubRecord) -> bool:
    """Whether a kept job list still had a job running when it was read."""
    return any(job["status"] != "completed" for job in run.fields["jobs"])


def _reread_wait(run: GitHubRecord) -> int:
    """How many more polls a kept job list serves before it is read again."""
    remaining = run.details.get("jobs_reread_wait")
    if type(remaining) is int and 0 < remaining <= UNFINISHED_JOBS_REFRESHES:
        return remaining
    return 0


def _waiting(run: GitHubRecord, polls: int) -> GitHubRecord:
    return replace(run, details={**run.details, "jobs_reread_wait": polls})


def _same_completed_attempt(
    earlier: GitHubRecord | None, current: GitHubRecord, attempt: int
) -> bool:
    return (
        earlier is not None
        and earlier.fields.get("status") == "completed"
        and isinstance(earlier.fields.get("conclusion"), str)
        and bool(earlier.fields["conclusion"])
        and earlier.fields.get("attempt") == attempt
        and earlier.fields.get("id") == current.fields["id"]
        and earlier.fields.get("head_sha") == current.fields["head_sha"]
        and type(earlier.details.get("workflow_id")) is int
        and earlier.details["workflow_id"] == current.details["workflow_id"]
        and earlier.details.get("repository") == current.details["repository"]
        and earlier.details.get("event") == current.details["event"]
    )


def _failed_step_name(job: Row) -> str | None:
    """The first named failure in the job's step list, when GitHub includes it."""
    steps = job.get("steps")
    if not isinstance(steps, list):
        return None
    for step in cast("list[object]", steps):
        if not isinstance(step, dict):
            continue
        row = obj(step)
        name = row.get("name")
        if row.get("conclusion") == "failure" and isinstance(name, str) and name.strip():
            return name
    return None


async def _workflow_jobs(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    run_id: int,
    attempt: int,
    *,
    verify_total: bool = False,
) -> list[Row]:
    jobs: list[Row] = []
    async for job in api.pages(
        client,
        token,
        f"/actions/runs/{run_id}/attempts/{attempt}/jobs",
        key="jobs",
        verify_total=verify_total,
    ):
        projected = _status(job)
        if (step_name := _failed_step_name(job)) is not None:
            projected["failed_step_name"] = step_name
        if job.get("check_run_url"):
            url = string(job["check_run_url"])
            prefix = f"{api.endpoint}/check-runs/"
            if url.startswith(prefix) and url.removeprefix(prefix).isascii():
                check_id = url.removeprefix(prefix)
                if check_id.isdecimal() and len(check_id) < 20:
                    projected["check_run_id"] = number(int(check_id))
        jobs.append(projected)
    if len({job["id"] for job in jobs}) != len(jobs):
        raise ValueError("GitHub returned duplicate workflow jobs")
    return jobs


def _workflow_record(row: Row, jobs: list[Row]) -> GitHubRecord:
    fields = _status(row)
    run_id, attempt = fields["id"], number(row["run_attempt"])
    fields.update({"head_sha": string(row["head_sha"]), "attempt": attempt, "jobs": jobs})
    details: Row = {"created_at": string(row["created_at"])}
    if row.get("workflow_id") is not None:
        details["workflow_id"] = number(row["workflow_id"])
    return GitHubRecord(
        f"{run_id}/{attempt}", "workflow_run", fields, details=details, fact=_state(fields)
    )
