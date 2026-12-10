"""Read-only merge readiness rules over a committed GitHub projection."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

from plotroom.core.events import format_time
from plotroom.core.github import ACTIVE_PULL_DETAIL_BUDGET, PULL_REQUESTS, FetchCursor, PullRequest
from plotroom.core.github_projection import (
    CHECKS,
    COMMIT_STATUS_BUCKETS,
    COMMIT_STATUSES,
    COMPARISON_CAUSES,
    KODUS_REVIEW,
    LABELS,
    MAIN,
    MAIN_CI,
    MAIN_CI_WINDOW,
    PULL_TEXT,
    THREADS,
    TIP_FIRST_SEEN,
    TIP_HAS_RUN,
    TIP_UNFINISHED,
    GitHubRecord,
    GitHubResource,
    checks_for_head,
    main_failure_reason,
    read_failure_reason,
    recorded_refusal,
    recorded_unreadable,
    refusal_reason,
    standing_failure_since,
    unresolved_threads,
)
from plotroom.core.kodus_review import KodusReviewPolicy, trusted_current_check
from plotroom.core.merge_flakes import FAILURES as MAIN_FAILURES
from plotroom.core.merge_flakes import EventLookup, main_check_is_flake
from plotroom.core.merge_lane import MergeLaneIndex, merge_lane_evidence
from plotroom.core.merge_overlap import (
    ALLOW_OVERLAP,
    PULL_COMPARISON,
    overlap_label_is_bound,
    pinned_overlap,
)

if TYPE_CHECKING:
    from plotroom.core.lanes import Lane
    from plotroom.core.unit_of_work import UnitOfWork
    from plotroom.ports.store import Transaction

type ExitClass = Literal[0, 1, 2, 3, 4, 5]
type VerdictKind = Literal["MERGE", "REFUSE"]
type MainVerdictKind = Literal["green", "red", "none", "unreadable"]

_PENDING_STATUSES = frozenset(
    {"expected", "in_progress", "pending", "queued", "requested", "waiting"}
)
PASS_CONCLUSIONS = frozenset({"success", "neutral", "cancelled", "skipped"})
FAIL_CONCLUSIONS = frozenset({"action_required", "error", "failure", "timed_out"})
_MAIN_JOB_CONCLUSIONS = PASS_CONCLUSIONS | FAIL_CONCLUSIONS | {"stale", "startup_failure"}
# Match the clerk's word boundary and literal space with ASCII keyword case folding.
_CLOSING_KEYWORD = re.compile(
    r"(?ai:\b(?:close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved)) #[0-9]+"
)
KEYWORDS_OK = "keywords-ok"


FRESHNESS_INTERVALS = 2  # the gate's evidence window, in polling periods
RECONCILE_EVERY = 60  # polling cycles between full pull request list walks
POLL_CYCLE = "poll_cycle"  # the resource the poller records its measured cycle in
MAX_WINDOW = timedelta(minutes=15)  # the longest evidence window a slow cycle can earn
DEFAULT_MAIN_TIP_GRACE_SECONDS = 90


@dataclass(frozen=True)
class GatePolicy:
    min_checks: int | None = None
    ignore_checks: tuple[str, ...] = ()
    max_age: timedelta = timedelta(minutes=2)
    pull_max_age: timedelta | None = None
    ci_workflow: str | None = None
    fix_label: str | None = None
    authorized_label_logins: tuple[str, ...] = ()
    skip_label: str | None = None
    merge_method: Literal["merge", "squash", "rebase"] = "merge"
    controller_merges: bool = False
    kodus_review: KodusReviewPolicy | None = None
    # The checks a merge made outside the gate is judged by; empty means every one not ignored.
    required_checks: tuple[str, ...] = ()
    # Wait for the configured workflow to dispatch and finish for the default branch's tip.
    wait_for_main_tip: bool = False
    # Dispatch wait. Main CI evidence ages under max_age like the other poll reads.
    main_tip_grace: timedelta = timedelta(seconds=DEFAULT_MAIN_TIP_GRACE_SECONDS)


@dataclass(frozen=True)
class GateSnapshot:
    pull: PullRequest | None
    checks: GitHubResource | None
    pull_cursor: FetchCursor | None = None
    github_unavailable: bool = False
    threads: GitHubResource | None = None
    main_ci: GitHubResource | None = None
    labels: GitHubResource | None = None
    main_flakes: frozenset[tuple[str, int]] = frozenset()
    freeze_reason: str | None = None
    main: GitHubResource | None = None
    comparison: GitHubResource | None = None
    lane: Lane | None = None
    earlier_pull: int | None = None
    ambiguous_lane: bool = False
    pull_text: GitHubResource | None = None
    kodus_review: GitHubResource | None = None
    commit_statuses: GitHubResource | None = None
    detail_capacity_exceeded: bool = False
    poll_cycle: GitHubResource | None = None


@dataclass(frozen=True)
class GateReason:
    code: str
    detail: str
    exit_class: ExitClass = 2


# What GateVerdict.as_of measures.
GATE_AS_OF_IS = (
    "the oldest observation among the verdict's inputs, whether or not a rule evaluated it, "
    "and not the age of the others: as_of_input names that input and inputs gives each "
    "input's own observation time"
)


@dataclass(frozen=True)
class GateInput:
    """One input a verdict's ``as_of`` is taken over, and when it was observed."""

    name: str
    as_of: str


@dataclass(frozen=True)
class GateVerdict:
    verdict: VerdictKind
    reasons: tuple[GateReason, ...]
    exit_class: ExitClass
    head_sha: str | None
    as_of: str | None
    as_of_is: str = GATE_AS_OF_IS
    as_of_input: str | None = None
    inputs: tuple[GateInput, ...] = ()


@dataclass(frozen=True)
class MainVerdict:
    kind: MainVerdictKind
    detail: str
    branch: str | None = None
    head_sha: str | None = None
    run: GitHubRecord | None = None  # the completed run that decided a green or red verdict
    # The tip's canceled run, when the tip has no completed verdict of its own.
    unverified: GitHubRecord | None = None


def observation_time(value: str) -> datetime | None:
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.utcoffset() is not None else None


def fresh(value: str, now: datetime, max_age: timedelta) -> bool:
    observed = observation_time(value)
    return observed is not None and timedelta() <= now - observed <= max_age


def _measure(value: object) -> float | None:
    """A positive, finite number of seconds from a stored attribute, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        seconds = float(value)  # an absurdly large integer overflows here
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def cycle_period(cycle: GitHubResource | None) -> float | None:
    """The polling period the poller measured, in seconds, or None when it has not said."""
    return (
        _measure(cycle.attributes.get("period")) if cycle is not None and cycle.complete else None
    )


def walk_span(cycle: GitHubResource | None) -> float | None:
    """The longest time a pull request row can go unrefreshed, from the poller, in seconds."""
    return (
        _measure(cycle.attributes.get("walk_span"))
        if cycle is not None and cycle.complete
        else None
    )


def evidence_window(configured: timedelta, period: float | None) -> timedelta:
    """The evidence window a measured polling period earns: never below the configured one."""
    if period is None:
        return configured
    seconds = min(period, MAX_WINDOW.total_seconds() / FRESHNESS_INTERVALS)
    return max(configured, timedelta(seconds=FRESHNESS_INTERVALS * seconds))


def cycle_elapsed(cycle: GitHubResource | None, now: datetime) -> float | None:
    """Seconds since the cycle in progress began, when the poller says one is running."""
    if cycle is None or not cycle.complete or not isinstance(cycle.attributes.get("began"), str):
        return None
    began = observation_time(cycle.attributes["began"])
    return _measure((now - began).total_seconds()) if began is not None else None


def widen_for_cycle(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> GatePolicy:
    """Stretch the evidence window to fit the poller's measured period, within a cap.

    Every input is refreshed once a cycle, so its age just before the refresh is the period. A
    window shorter than that refuses all evidence on a repository whose cycle is slow, however
    healthy polling is. The window never shrinks below the configured one; a period past the
    cap, or a poller that has stopped, still leaves the evidence older than the window.

    Until the first cycle has finished there is no measure, so the window is the configured one
    plus the time the cycle in progress has run (the cycle lasts at least that long). It stops
    growing at the cap, so a poller that stopped mid-cycle still turns stale.
    """
    period = cycle_period(snapshot.poll_cycle)
    if period is None:
        elapsed = cycle_elapsed(snapshot.poll_cycle, now)
        if elapsed is None:
            return policy
        # The cutoff stays where it was when the cycle began: evidence that was fresh then stays
        # fresh, and evidence that was stale then stays stale, however long the cycle runs. (A
        # window that grew faster than the evidence aged would make old evidence fresh again.)
        # Evidence read during the cycle is younger than the cycle, so it is always inside.
        max_age = max(policy.max_age, min(MAX_WINDOW, policy.max_age + timedelta(seconds=elapsed)))
        # The pull request row window rests on the cycles between full walks, which a lower bound
        # does not measure, so it is only kept as wide as the evidence window.
        pull_age = max(policy.pull_max_age, max_age) if policy.pull_max_age else None
        return replace(policy, max_age=max_age, pull_max_age=pull_age)
    max_age = evidence_window(policy.max_age, period)
    # A pull request row nothing touched is refreshed only by the full list walk, every
    # RECONCILE_EVERY cycles: so by the cycles, or by the longest time between walks.
    # A cycle fits the evidence window up to the cap, so its walks are RECONCILE_EVERY of it apart.
    seconds = min(period, MAX_WINDOW.total_seconds())
    pull_age = timedelta(seconds=(RECONCILE_EVERY + 2) * seconds)
    widest = (RECONCILE_EVERY + 2) * MAX_WINDOW.total_seconds()
    if (span := walk_span(snapshot.poll_cycle)) is not None:
        pull_age = max(pull_age, timedelta(seconds=min(span + 2 * seconds, widest)))
    return replace(
        policy,
        max_age=max_age,
        pull_max_age=max(policy.pull_max_age, pull_age) if policy.pull_max_age else None,
    )


def _projection_reason(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> GateReason | None:
    if type(policy.min_checks) is not int or policy.min_checks < 1:
        return GateReason("minimum_checks_unconfigured", "set the minimum to at least one check", 1)
    pull, cursor = snapshot.pull, snapshot.pull_cursor
    if snapshot.github_unavailable or pull is None or not pull.head_sha:
        return GateReason("pr_unavailable", "could not read the pull request head", 1)
    if not pull.complete:
        return GateReason("pr_incomplete", "pull request evidence is incomplete")
    if pull.state != "open":
        return GateReason("pr_not_open", "pull request is not open")
    # The incremental cursor confirms that polling is current. Individual rows may be
    # older until a full reconciliation includes them again.
    pull_max_age = policy.pull_max_age if cursor is not None else None
    if not fresh(pull.as_of, now, pull_max_age or policy.max_age) or (
        cursor is not None and not fresh(cursor.as_of, now, policy.max_age)
    ):
        return GateReason("pr_stale", "pull request evidence is stale")
    return None


def _check_buckets(checks: GitHubResource, head_sha: str) -> list[tuple[str, str]] | None:
    latest = checks_for_head(checks, head_sha)
    if latest is None:
        return None
    buckets: list[tuple[str, str]] = []
    for check in latest:
        status, conclusion = check.fields.get("status"), check.fields.get("conclusion")
        if not isinstance(status, str) or (
            conclusion is not None and not isinstance(conclusion, str)
        ):
            return None
        if status in _PENDING_STATUSES and conclusion is None:
            bucket = "pending"
        elif status != "completed":
            return None
        elif conclusion == "stale":
            bucket = "pending"
        elif conclusion in PASS_CONCLUSIONS:
            bucket = "pass"
        elif conclusion in FAIL_CONCLUSIONS:
            bucket = "fail"
        else:
            return None
        buckets.append((check.fields["name"], bucket))
    return buckets


def commit_status_buckets(statuses: GitHubResource) -> list[tuple[str, str]] | None:
    # The provider lists statuses newest first. Keep other creators' reports
    # even when they reuse a context name.
    latest: dict[tuple[str, int], tuple[str, str]] = {}
    seen: set[int] = set()
    for row in statuses.records:
        context, state = row.fields.get("context"), row.fields.get("state")
        identifier, creator = row.fields.get("id"), row.fields.get("creator_id")
        if (
            row.kind != "commit_status"
            or type(identifier) is not int
            or not 0 < identifier <= 2**63 - 1
            or identifier in seen
            or row.key != str(identifier)
            or type(creator) is not int
            or not 0 < creator <= 2**63 - 1
            or not isinstance(context, str)
            or not context.strip()
            or not isinstance(state, str)
            or state not in COMMIT_STATUS_BUCKETS
        ):
            return None
        seen.add(identifier)
        latest.setdefault((context.casefold(), creator), (context, COMMIT_STATUS_BUCKETS[state]))
    return list(latest.values())


def _unreadable_message(
    resource: str, evidence: GitHubResource | None, plain: str, label: str | None = None
) -> str:
    """A recorded refusal, else the failed read with when it began failing when ``label`` names it.

    One failed read is not yet a standing failure: it reads plainly, as a failing default-branch
    read does on its first cycle.
    """
    refused = recorded_refusal(evidence)
    if refused is not None:
        return refusal_reason(resource, refused["status"])
    if label is not None and (since := standing_failure_since(evidence)) is not None:
        return f"could not read {plain}: {read_failure_reason(label, since)}"
    return f"could not read {plain}"


# A head whose checks no poll has read yet. Not a failed read: the controller opens no item for it.
CHECKS_NOT_READ = "checks_not_read"


def _rule_checks(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> GateReason | None:
    pull, checks = snapshot.pull, snapshot.checks
    if pull is not None and checks is None:
        return GateReason(
            CHECKS_NOT_READ, f"the checks of head {pull.head_sha[:8]} have not been read yet"
        )
    if pull is None or checks is None or not checks.complete:
        return GateReason(
            "checks_unreadable", _unreadable_message(CHECKS, checks, "the checks", "check runs")
        )
    if not fresh(checks.as_of, now, policy.max_age):
        return GateReason("checks_stale", "check evidence is stale")
    buckets = _check_buckets(checks, pull.head_sha)
    if buckets is None:
        return GateReason("checks_unreadable", "could not read the checks")
    statuses = snapshot.commit_statuses
    unreadable = GateReason(
        "commit_statuses_unreadable",
        _unreadable_message(COMMIT_STATUSES, statuses, "the commit statuses"),
    )
    if (
        statuses is None
        or not statuses.complete
        or statuses.attributes.get("repository") != pull.repository
        or statuses.attributes.get("head_sha") != pull.head_sha
        or type(statuses.attributes.get("checks_generation")) is not int
        or statuses.attributes["checks_generation"] != checks.generation
    ):
        return unreadable
    if not fresh(statuses.as_of, now, policy.max_age):
        return GateReason("commit_statuses_stale", "commit status evidence is stale")
    status_buckets = commit_status_buckets(statuses)
    if status_buckets is None:
        return unreadable
    check_names = {name for name, _ in buckets}
    status_names = {context.casefold() for context, _ in status_buckets}
    buckets.extend(status_buckets)
    pending = sum(bucket == "pending" for _, bucket in buckets)
    if pending:
        return GateReason("checks_pending", f"{pending} checks pending")
    minimum = policy.min_checks
    total = len(check_names) + len(status_names - {name.casefold() for name in check_names})
    if minimum is not None and total < minimum:
        return GateReason(
            "checks_below_minimum",
            f"only {total} checks have reported (at least {minimum} expected)",
        )
    failures = sorted(
        {name for name, bucket in buckets if bucket == "fail" and name not in policy.ignore_checks}
    )
    if failures:
        return GateReason("checks_failing", f"failing: {'; '.join(failures)}")
    return None


def _rule_review_threads(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> GateReason | None:
    pull, threads = snapshot.pull, snapshot.threads
    incomplete = GateReason("review_threads_incomplete", "could not read the review threads")
    if (
        pull is None
        or threads is None
        or not threads.complete
        or threads.attributes.get("head_sha") != pull.head_sha
        or type(threads.attributes.get("pull_version")) is not int
        or threads.attributes["pull_version"] != pull.version
        or not fresh(threads.as_of, now, policy.max_age)
    ):
        return incomplete
    if len({thread.key for thread in threads.records}) != len(threads.records) or any(
        thread.kind != "review_thread"
        or not thread.key
        or thread.fields.get("id") != thread.key
        or thread.fields.get("number") != pull.number
        or type(thread.fields.get("resolved")) is not bool
        for thread in threads.records
    ):
        return incomplete
    unresolved = unresolved_threads(threads)
    if unresolved:
        return GateReason("review_threads_unresolved", f"{len(unresolved)} unresolved threads")
    return None


def failed_main_jobs(run: GitHubRecord) -> tuple[int | None, ...] | None:
    """Return failed Check Runs IDs, retaining an unlinked job as an unmatched failure.

    A canceled run can be cut off with jobs unfinished, which do not hide its failed ones.
    """
    if run.details.get("jobs_complete") is not True:
        return None
    jobs = run.fields.get("jobs")
    if not isinstance(jobs, list):
        return None
    failed: list[int | None] = []
    for entry in cast("list[Any]", jobs):
        if not isinstance(entry, dict):
            return None
        job = cast("dict[str, Any]", entry)
        conclusion = job.get("conclusion")
        if job.get("status") != "completed" and run.fields.get("conclusion") == "cancelled":
            continue
        if (
            job.get("status") != "completed"
            or not isinstance(conclusion, str)
            or conclusion not in _MAIN_JOB_CONCLUSIONS
        ):
            return None
        if conclusion in MAIN_FAILURES:
            identifier = job.get("check_run_id")
            failed.append(identifier if type(identifier) is int and identifier > 0 else None)
    linked = [identifier for identifier in failed if identifier is not None]
    if len(set(linked)) != len(linked):
        return None
    return tuple(failed)


async def read_main_flakes(
    view: EventLookup, repository: str, main: GitHubResource | None
) -> frozenset[tuple[str, int]]:
    if main is None or not main.complete:
        return frozenset()
    failures: set[tuple[str, int]] = {
        (head, check_id)
        for run in main.records[:MAIN_CI_WINDOW]
        if isinstance(head := run.fields.get("head_sha"), str) and head
        for check_id in failed_main_jobs(run) or ()
        if check_id is not None
    }
    return frozenset(
        [
            (head, check_id)
            for head, check_id in sorted(failures)
            if await main_check_is_flake(view, repository, head, check_id)
        ]
    )


async def load_gate_snapshot(
    reader: Transaction | UnitOfWork,
    repository: str | None,
    number: int,
    *,
    lane_index: MergeLaneIndex | None = None,
) -> GateSnapshot:
    """Read all gate inputs from one consistent transaction."""
    freeze_reason = await reader.deploy_freeze()
    if repository is None:
        return GateSnapshot(None, None, freeze_reason=freeze_reason)
    pull = await reader.pull_request(repository, number)
    scope = str(number)
    cursor = await reader.fetch_cursor(repository, PULL_REQUESTS)
    checks = (
        await reader.github_resource(repository, CHECKS, pull.head_sha)
        if pull is not None
        else None
    )
    main_ci = await reader.github_resource(repository, MAIN_CI, "")
    lane, earlier_pull, ambiguous_lane = (
        lane_index.evidence(pull)
        if lane_index is not None
        else await merge_lane_evidence(reader, pull)
    )
    return GateSnapshot(
        pull,
        checks,
        cursor,
        threads=await reader.github_resource(repository, THREADS, scope),
        main_ci=main_ci,
        labels=await reader.github_resource(repository, LABELS, scope),
        main_flakes=await read_main_flakes(reader, repository, main_ci),
        freeze_reason=freeze_reason,
        main=await reader.github_resource(repository, MAIN, ""),
        comparison=await reader.github_resource(repository, PULL_COMPARISON, scope),
        lane=lane,
        earlier_pull=earlier_pull,
        ambiguous_lane=ambiguous_lane,
        pull_text=await reader.github_resource(repository, PULL_TEXT, scope),
        kodus_review=await reader.github_resource(repository, KODUS_REVIEW, scope),
        commit_statuses=await reader.github_resource(repository, COMMIT_STATUSES, pull.head_sha)
        if pull is not None
        else None,
        detail_capacity_exceeded=await reader.detail_capacity_exceeded(repository),
        poll_cycle=await reader.github_resource(repository, POLL_CYCLE, ""),
    )


def determine_main_verdict(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> MainVerdict:
    """Read the newest usable run in the configured workflow's completed history.

    A canceled run counts only when it is the tip's: its failed jobs make main red. A tip whose
    canceled run shows no failure, and that no other run judged, is not green on the strength of
    an older commit.
    """
    policy = widen_for_cycle(snapshot, policy, now)
    main = snapshot.main_ci
    if policy.ci_workflow is None:
        return MainVerdict("none", "the CI workflow is not configured")
    unreadable = MainVerdict("unreadable", "could not list the CI runs")
    if (
        main is None
        or not main.complete
        or main.attributes.get("workflow") != policy.ci_workflow
        or not fresh(main.as_of, now, policy.max_age)
    ):
        if (since := standing_failure_since(main)) is not None:
            detail = f"{unreadable.detail}: {main_failure_reason(MAIN_CI, since)}"
            return replace(unreadable, detail=detail)
        return unreadable
    branch, tip = main.attributes.get("branch"), main.attributes.get("head_sha")
    if not isinstance(branch, str) or not branch or not isinstance(tip, str) or not tip:
        return unreadable
    canceled: GitHubRecord | None = None  # the tip's newest canceled run showing no failure
    tip_judged = False  # another run of the tip failed, and every failure is a proven flake
    for run in main.records[:MAIN_CI_WINDOW]:
        head, conclusion = run.fields.get("head_sha"), run.fields.get("conclusion")
        identifier = run.fields.get("id")
        if (
            run.kind != "workflow_run"
            or run.fields.get("status") != "completed"
            or not isinstance(head, str)
            or not head
            or not isinstance(conclusion, str)
            or not conclusion
            or type(identifier) is not int
            or identifier < 1
        ):
            return unreadable
        detail = f"{conclusion} {head[:8]}"
        if conclusion == "skipped" or (conclusion == "cancelled" and head != tip):
            continue
        unverified = None if tip_judged or head == tip else canceled
        if conclusion == "success":
            if unverified is None:
                return MainVerdict("green", detail, branch, tip, run)
            break
        if conclusion != "startup_failure":
            failures = failed_main_jobs(run)
            if failures is None:
                return MainVerdict(
                    "unreadable",
                    f"the jobs of run {identifier} could not be read ({head[:8]})",
                    branch,
                    tip,
                )
            if not any(
                check is None or (head, check) not in snapshot.main_flakes for check in failures
            ):
                if head == tip:
                    if conclusion == "cancelled":
                        canceled = canceled or run
                    elif failures:
                        tip_judged = True
                continue
        if unverified is None:
            return MainVerdict("red", detail, branch, tip, run)
        detail = f"{detail}; {_unverified_tip(unverified, tip)}"
        return MainVerdict("red", detail, branch, tip, run, unverified)
    if canceled is not None and not tip_judged:
        detail = _unverified_tip(canceled, tip)
        return MainVerdict("none", detail, branch, tip, unverified=canceled)
    return MainVerdict("none", "no completed CI run with a verdict", branch, tip)


def _unverified_tip(run: GitHubRecord, tip: str) -> str:
    return f"the tip has no completed CI verdict (run {run.fields['id']} canceled, {tip[:8]})"


def _bound_pull_evidence(
    resource: GitHubResource, pull: PullRequest, policy: GatePolicy, now: datetime
) -> bool:
    attributes = resource.attributes
    return (
        resource.complete
        and fresh(resource.as_of, now, policy.max_age)
        and attributes.get("head_sha") == pull.head_sha
        and type(attributes.get("pull_version")) is int
        and attributes["pull_version"] == pull.version
        and attributes.get("pull_updated_at") == pull.updated_at
    )


def current_label_evidence(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> GitHubResource | None:
    policy = widen_for_cycle(snapshot, policy, now)
    pull, labels = snapshot.pull, snapshot.labels
    if (
        pull is None
        or labels is None
        or not _bound_pull_evidence(labels, pull, policy, now)
        or not isinstance(labels.attributes.get("labels"), dict)
        or not isinstance(labels.attributes.get("label_provenance"), dict)
    ):
        return None
    return labels


def authorized_label(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime, label: str | None
) -> int | None:
    labels = current_label_evidence(snapshot, policy, now)
    if label is None or labels is None:
        return None
    active = cast("dict[str, Any]", labels.attributes["labels"])
    provenance = cast("dict[str, Any]", labels.attributes["label_provenance"])
    raw_event = provenance.get(label)
    if not isinstance(raw_event, dict):
        return None
    event = cast("dict[str, Any]", raw_event)
    if event.get("actor_type") != "User":
        return None
    login, event_id = event.get("login"), event.get("event_id")
    if (
        not isinstance(login, str)
        or login != active.get(label)
        or login.lower() not in policy.authorized_label_logins
        or type(event_id) is not int
        or event_id < 1
    ):
        return None
    return event_id


MAIN_TIP_UNFINISHED = "main_tip_unfinished"
MAIN_CI_READ_EXPIRED = GateReason(
    MAIN_TIP_UNFINISHED, "the main CI read is older than the evidence window"
)


def _main_ci_read_expired(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> bool:
    """Recognize an aged observation of the configured workflow for pinned confirmation."""
    ci = snapshot.main_ci
    return (
        policy.wait_for_main_tip
        and policy.ci_workflow is not None
        and ci is not None
        and ci.complete
        and ci.attributes.get("workflow") == policy.ci_workflow
        and (read_at := observation_time(ci.as_of)) is not None
        and now - read_at > policy.max_age
    )


def _rule_main(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> GateReason | None:
    verdict = determine_main_verdict(snapshot, policy, now)
    if verdict.kind == "green":
        return None
    branch = verdict.branch or "main"
    # These refusals come before the overlap rule's, so they also name a failing run list.
    since = standing_failure_since(snapshot.main)
    also = "" if since is None else f"; {main_failure_reason(MAIN, since)}"
    if verdict.kind == "red":
        if authorized_label(snapshot, policy, now, policy.fix_label) is not None:
            return None
        detail = f"{branch}'s latest CI verdict is red: {verdict.detail}{also}"
        return GateReason("main_red", detail, 5)
    return GateReason(
        "main_no_verdict", f"{branch} has no usable CI verdict: {verdict.detail}{also}"
    )


def _rule_main_tip(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> GateReason | None:
    """Require current evidence of CI dispatch and wait for an unfinished run of a green tip.

    Asked only of a pull request nothing else refuses, so that it hides no other reason. Only the
    gate waits: the red-main item and the other readers of the verdict keep judging completed
    runs.
    """
    ci = snapshot.main_ci
    if not policy.wait_for_main_tip or ci is None:
        return None
    grace = policy.main_tip_grace
    runs = ci.attributes.get(TIP_UNFINISHED)
    has_run = ci.attributes.get(TIP_HAS_RUN)
    if runs == [] and has_run is True:
        return None
    verdict = determine_main_verdict(snapshot, policy, now)
    tip = f"{verdict.branch}'s tip {(verdict.head_sha or '')[:8]}"
    if runs is None:  # evidence read before the setting was on
        return GateReason(MAIN_TIP_UNFINISHED, f"{tip} has not been asked for unfinished CI runs")
    if runs == []:
        seen = ci.attributes.get(TIP_FIRST_SEEN)
        first_seen = observation_time(seen) if isinstance(seen, str) else None
        read_at = observation_time(ci.as_of)
        if first_seen is None or read_at is None or has_run is not False:
            return GateReason(MAIN_TIP_UNFINISHED, f"{tip} has not been checked for a CI run")
        if now - first_seen < grace:
            return GateReason(MAIN_TIP_UNFINISHED, f"no CI run has started for {tip} yet")
        if read_at - first_seen < grace:
            return GateReason(MAIN_TIP_UNFINISHED, f"{tip} needs a CI read after the grace period")
        return None
    if verdict.kind != "green":
        return None  # a red main waived by the fix label need not wait for an unfinished run
    named = ", ".join(str(run) for run in cast("list[int]", runs))
    return GateReason(MAIN_TIP_UNFINISHED, f"{tip} has an unfinished CI run: {named}")


STALE_CI = "stale_ci"


# A comparison not read yet for the PR's current head and the default branch's tip. Not a failed
# read: the controller opens no item for it.
OVERLAP_NOT_COMPARED = "overlap_not_compared"
_UNCOMPARED = "could not compare the PR with the default branch"


def _overlap_unreadable(cause: str) -> GateReason:
    return GateReason("overlap_unreadable", f"{_UNCOMPARED}: {cause}")


def _short(value: object) -> str:
    return value[:8] if isinstance(value, str) and value else "unknown"


def _uncompared_reason(
    pull: PullRequest, comparison: GitHubResource | None, branch: str, tip: str
) -> GateReason:
    """Why the comparison gives no verdict for this head and tip: not read yet, or why not.

    A refusal or a failing streak comes first: a failed read merges into the row, which keeps the
    head and tip of the last good read, so a read that keeps failing is never "not read yet".
    """
    gone = _overlap_unreadable("the PR's head repository is gone")

    def not_compared(why: str) -> GateReason:
        detail = f"head {pull.head_sha[:8]} has not been compared with {branch}'s tip {tip[:8]} yet"
        return GateReason(OVERLAP_NOT_COMPARED, f"{detail}: {why}")

    if comparison is None:
        return gone if pull.head_repository is None else not_compared("no comparison is stored")
    attributes = comparison.attributes
    pinned = attributes.get("head_sha") == pull.head_sha and attributes.get("main_tip") == tip
    if not comparison.complete:
        if (refused := recorded_refusal(comparison)) is not None:
            return _overlap_unreadable(refusal_reason(PULL_COMPARISON, refused["status"]))
        if (since := standing_failure_since(comparison)) is not None:
            return _overlap_unreadable(read_failure_reason("comparison", since))
        cause = recorded_unreadable(comparison)
        if cause is not None and pinned:
            return _overlap_unreadable(COMPARISON_CAUSES[cause])
        if pull.head_repository is None:
            return gone
        if cause is None:
            return _overlap_unreadable("the last comparison read did not complete")
    if attributes.get("head_sha") != pull.head_sha:
        return not_compared(
            f"the stored comparison is for head {_short(attributes.get('head_sha'))}"
        )
    if attributes.get("main_tip") != tip:
        return not_compared(
            f"the stored comparison is for tip {_short(attributes.get('main_tip'))}"
        )
    if (stored := attributes.get("branch")) != branch:
        named = stored if isinstance(stored, str) and stored else "unknown"
        return not_compared(f"the stored comparison is for branch {named}")
    if (
        attributes.get("pull_version") != pull.version
        or attributes.get("pull_updated_at") != pull.updated_at
    ):
        return not_compared("the PR changed after its comparison was read")
    return _overlap_unreadable("the stored comparison cannot be read")


def _rule_overlap(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime, *, use_projected_tip: bool = False
) -> GateReason | None:
    pull, main, comparison = snapshot.pull, snapshot.main, snapshot.comparison
    if use_projected_tip and main is not None:
        branch, tip = main.attributes.get("branch"), main.attributes.get("head_sha")
    else:
        verdict = determine_main_verdict(snapshot, policy, now)
        branch, tip = verdict.branch, verdict.head_sha
    if (since := standing_failure_since(main)) is not None:
        return _overlap_unreadable(main_failure_reason(MAIN, since))
    if pull is None:
        return _overlap_unreadable("the pull request is unknown")
    if not isinstance(branch, str) or not branch or not isinstance(tip, str) or not tip:
        return _overlap_unreadable("the default branch's tip is unknown")
    if main is None:
        return GateReason(OVERLAP_NOT_COMPARED, f"{branch}'s run list has not been read yet")
    if not main.complete:
        return _overlap_unreadable(f"the read of {branch}'s run list did not complete")
    if not fresh(main.as_of, now, policy.max_age):
        return GateReason(
            OVERLAP_NOT_COMPARED,
            f"{branch}'s run list was last read at {main.as_of}, outside the evidence window",
        )
    listed = main.attributes.get("head_sha")
    if main.attributes.get("branch") != branch or listed != tip:
        return GateReason(
            OVERLAP_NOT_COMPARED,
            f"{branch}'s run list shows tip {_short(listed)} and its CI runs show tip {tip[:8]}; "
            "the two reads have not caught up with each other",
        )
    # Only a complete comparison waits on its age: a refused or failing read names its cause.
    if (
        comparison is not None
        and comparison.complete
        and not fresh(comparison.as_of, now, policy.max_age)
    ):
        return GateReason(
            OVERLAP_NOT_COMPARED,
            f"head {pull.head_sha[:8]} has not been compared with {branch}'s tip {tip[:8]} "
            f"since {comparison.as_of}, outside the evidence window",
        )
    overlap = pinned_overlap(comparison, pull, branch, tip)
    if overlap is None:
        return _uncompared_reason(pull, comparison, branch, tip)
    merge_base, paths = overlap
    if not paths:
        return None
    event = authorized_label(snapshot, policy, now, ALLOW_OVERLAP)
    if event is not None and overlap_label_is_bound(snapshot.labels, pull, event):
        return None
    detail = (
        f"{branch} changed these PR files since the PR's base {merge_base[:8]} "
        "(stale CI: update the branch and run CI again):"
    )
    return GateReason(STALE_CI, "\n".join((detail, *(f"  {path}" for path in paths))), 3)


def _rule_closing_keywords(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> GateReason | None:
    pull, text = snapshot.pull, snapshot.pull_text
    unreadable = GateReason("pull_text_unreadable", "could not read the PR body and commits")
    if pull is None or text is None or not _bound_pull_evidence(text, pull, policy, now):
        return unreadable
    body = text.attributes.get("body")
    expected = text.attributes.get("commit_count")
    messages = text.attributes.get("commit_messages")
    if (
        not isinstance(body, str)
        or not isinstance(messages, list)
        or type(expected) is not int
        or expected < 1
        or len(cast("list[object]", messages)) != expected
        or any(not isinstance(message, str) for message in cast("list[object]", messages))
    ):
        return unreadable
    has_closing_keyword = _CLOSING_KEYWORD.search(body) is not None or any(
        _CLOSING_KEYWORD.search(message) for message in cast("list[str]", messages)
    )
    if has_closing_keyword and authorized_label(snapshot, policy, now, KEYWORDS_OK) is None:
        return GateReason("closing_keywords", "closing keywords would close issues", 4)
    return None


type GateRule = Callable[[GateSnapshot, GatePolicy, datetime], GateReason | None]
GATE_RULES: tuple[GateRule, ...] = (
    _rule_checks,
    _rule_review_threads,
    _rule_main,
    _rule_overlap,
    _rule_closing_keywords,
)


def _rule_kodus_review(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> GateReason | None:
    review_policy = policy.kodus_review
    if review_policy is None:
        return None
    missing = GateReason("kodus_review_unverified", "could not verify completed Kodus review")
    pull, review, checks = snapshot.pull, snapshot.kodus_review, snapshot.checks
    if (
        pull is None
        or review is None
        or checks is None
        or not _bound_pull_evidence(review, pull, policy, now)
    ):
        return missing
    proof = review.attributes
    check_id = proof.get("check_id")
    fingerprint = proof.get("check_fingerprint")
    if (
        proof.get("repository") != pull.repository
        or type(proof.get("pull_number")) is not int
        or proof["pull_number"] != pull.number
        or type(proof.get("pull_id")) is not int
        or proof["pull_id"] < 1
        or type(proof.get("app_id")) is not int
        or proof["app_id"] != review_policy.app_id
        or proof.get("app_slug") != review_policy.app_slug
        or proof.get("check_name") != review_policy.check_name
        or type(check_id) is not int
        or check_id < 1
        or not isinstance(fingerprint, str)
        or not fingerprint
    ):
        return missing
    if proof.get("mode") == "reviewed" and trusted_current_check(
        review_policy, checks, pull.head_sha, check_id, fingerprint, "success"
    ):
        return None
    opening = review_policy.opening_head(pull.repository, pull.number)
    if (
        proof.get("mode") == "cadence-skip"
        and snapshot.threads is not None
        and proof.get("answered_threads")
        == sorted(thread.key for thread in snapshot.threads.records)
        and opening is not None
        and proof["pull_id"] == opening.pull_id
        and proof.get("created_at") == opening.created_at
        and proof.get("opening_sha") == opening.head_sha
        and opening.head_sha != pull.head_sha
        and type(proof.get("opening_check_id")) is int
        and proof["opening_check_id"] > 0
        and proof["opening_check_id"] != check_id
        and trusted_current_check(
            review_policy, checks, pull.head_sha, check_id, fingerprint, "skipped"
        )
    ):
        return None
    return missing


def active_skip_label(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> bool:
    labels = current_label_evidence(snapshot, policy, now)
    return (
        policy.skip_label is not None
        and labels is not None
        and (policy.skip_label in labels.attributes["labels"])
    )


def gate_inputs(snapshot: GateSnapshot, policy: GatePolicy) -> tuple[GateInput, ...]:
    """The inputs a verdict's ``as_of`` is taken over, oldest first.

    An input with no usable observation time is left out. Inputs observed at the same moment
    keep the order below, so the verdict's ``as_of_input`` is the first of them.
    """
    observed = (
        ("pull_request", snapshot.pull),
        ("pull_list_poll", snapshot.pull_cursor),
        ("checks", snapshot.checks),
        ("commit_statuses", snapshot.commit_statuses),
        ("review_threads", snapshot.threads),
        ("main_ci", snapshot.main_ci),
        ("labels", snapshot.labels),
        ("main", snapshot.main),
        ("comparison", snapshot.comparison),
        ("pull_text", snapshot.pull_text),
        ("kodus_review", snapshot.kodus_review if policy.kodus_review is not None else None),
    )
    timed = [
        (timestamp, name)
        for name, observation in observed
        if observation is not None
        if (timestamp := observation_time(observation.as_of)) is not None
    ]
    timed.sort(key=lambda entry: entry[0])
    return tuple(GateInput(name, format_time(timestamp)) for timestamp, name in timed)


def evaluate_gate(
    snapshot: GateSnapshot,
    policy: GatePolicy,
    now: datetime,
    *,
    expected_head_sha: str | None = None,
    expected_main_sha: str | None = None,
) -> GateVerdict:
    """Return the first refusal in clerk order, with the inputs and the oldest of them."""
    policy = widen_for_cycle(snapshot, policy, now)
    pull = snapshot.pull
    head = (pull.head_sha or None) if pull is not None else None
    inputs = gate_inputs(snapshot, policy)
    oldest = inputs[0] if inputs else None

    def verdict(kind: VerdictKind, *reasons: GateReason) -> GateVerdict:
        return GateVerdict(
            kind,
            reasons,
            reasons[0].exit_class if reasons else 0,
            head,
            None if oldest is None else oldest.as_of,
            as_of_input=None if oldest is None else oldest.name,
            inputs=inputs,
        )

    if snapshot.freeze_reason is not None:
        reason = GateReason("deploy_window", snapshot.freeze_reason)
        return verdict("REFUSE", reason)
    if (reason := _projection_reason(snapshot, policy, now)) is not None:
        return verdict("REFUSE", reason)
    if expected_head_sha is not None and head != expected_head_sha:
        reason = GateReason("head_moved", "the pull request head moved")
        return verdict("REFUSE", reason)
    if pull is not None and pull.draft:
        reason = GateReason("draft_pr", "the pull request is a draft")
        return verdict("REFUSE", reason)
    if active_skip_label(snapshot, policy, now):
        reason = GateReason("skip_label", "the pull request has the skip label")
        return verdict("REFUSE", reason)
    main_ci_expired = _main_ci_read_expired(snapshot, policy, now)
    # An expired CI read cannot establish a main pin. The live verdict will check it.
    if (
        expected_main_sha is not None
        and not main_ci_expired
        and determine_main_verdict(snapshot, policy, now).head_sha != expected_main_sha
    ):
        reason = GateReason("main_moved", "the default branch moved", 1)
        return verdict("REFUSE", reason)
    if snapshot.detail_capacity_exceeded:
        reason = GateReason(
            "detail_capacity_exceeded",
            f"more than {ACTIVE_PULL_DETAIL_BUDGET} open PRs exceed merge detail polling capacity",
        )
        return verdict("REFUSE", reason)
    for rule in GATE_RULES:
        # Check independent refusals before offering to refresh expired main CI.
        if main_ci_expired and rule in (_rule_main, _rule_overlap):
            continue
        if (reason := rule(snapshot, policy, now)) is not None:
            return verdict("REFUSE", reason)
    if policy.skip_label is not None and current_label_evidence(snapshot, policy, now) is None:
        reason = GateReason("skip_label_unreadable", "could not read the skip label")
        return verdict("REFUSE", reason)
    if pull is not None and pull.draft is None:
        reason = GateReason("draft_unreadable", "could not read the pull request draft state")
        return verdict("REFUSE", reason)
    if snapshot.ambiguous_lane:
        reason = GateReason("ambiguous_merge_lane", "multiple lanes match the pull request branch")
        return verdict("REFUSE", reason)
    if snapshot.earlier_pull is not None:
        reason = GateReason(
            "duplicate_lane_pr", f"PR #{snapshot.earlier_pull} is already open for this lane"
        )
        return verdict("REFUSE", reason)
    if (reason := _rule_kodus_review(snapshot, policy, now)) is not None:
        return verdict("REFUSE", reason)
    if main_ci_expired:
        # Only an actual overlap is conclusive without the workflow verdict's tip.
        overlap = _rule_overlap(snapshot, policy, now, use_projected_tip=True)
        if overlap is not None and overlap.code == STALE_CI:
            return verdict("REFUSE", overlap)
        return verdict("REFUSE", MAIN_CI_READ_EXPIRED)
    if (reason := _rule_main_tip(snapshot, policy, now)) is not None:
        return verdict("REFUSE", reason)
    return verdict("MERGE")
