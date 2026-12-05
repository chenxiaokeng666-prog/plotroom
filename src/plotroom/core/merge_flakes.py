"""Derive durable flake candidates from complete, read-only GitHub evidence."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from plotroom.core.events import Event, FieldSpec, NewEvent
from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.job_failure import is_exit_status

if TYPE_CHECKING:
    from plotroom.core.github import PullRequest
    from plotroom.core.unit_of_work import UnitOfWork


FLAKE_CANDIDATE = "flake_candidate"
FLAKE_EVENT = "core.flake_candidate"
MAIN_FLAKE_EVENT = "core.main_check_flake"
FLAKE_COMPARISONS = "flake_comparisons"
SOURCE = "core"
FAILURES = {"failure", "timed_out"}
MAX_MAIN_RUNS = 12
JUNIT_OPEN_STATES = ("deferred", "retry_deferred", "pending", "unavailable")

FAILURE_FIELDS = (
    FieldSpec("repository", "str"),
    FieldSpec("head_sha", "str"),
    FieldSpec("check_id", "int"),
)
FLAKE_FIELDS = (
    *FAILURE_FIELDS,
    FieldSpec("check_name", "str"),
    FieldSpec("run_url", "str", required=False),
    FieldSpec("pattern", "str"),
    FieldSpec("number", "int", required=False),
    FieldSpec("test_id", "str", required=False),
    FieldSpec("test_identity", "str", required=False),
    FieldSpec("path", "str", required=False),
    FieldSpec("success_head_sha", "str", required=False),
    FieldSpec("success_check_id", "int", required=False),
)


class EventLookup(Protocol):
    async def find_event(self, source: str, kind: str, upstream_id: str) -> Event | None: ...


def is_failure(record: GitHubRecord) -> bool:
    return record.fields["status"] == "completed" and record.fields.get("conclusion") in FAILURES


def _is_success(record: GitHubRecord) -> bool:
    return record.fields["status"] == "completed" and record.fields.get("conclusion") == "success"


def _failure_key(repository: str, sha: str, check_id: int) -> str:
    return f"{repository}:{sha}:{check_id}"


async def main_check_is_flake(
    view: EventLookup, repository: str, head_sha: str, check_id: int
) -> bool:
    return (
        await view.find_event(
            SOURCE, MAIN_FLAKE_EVENT, _failure_key(repository, head_sha, check_id)
        )
        is not None
    )


def prior_check_failures(checks: GitHubResource) -> tuple[GitHubRecord, ...]:
    return tuple(
        GitHubRecord(key, "check_run", row["fields"], details=row["details"])
        for key, row in checks.attributes.get("prior_failures", {}).items()
    )


def _same_check(failure: GitHubRecord, success: GitHubRecord) -> bool:
    app = failure.details.get("app_id")
    suite = failure.details.get("suite_id")
    same_head = failure.fields["head_sha"] == success.fields["head_sha"]
    prior: dict[str, int] = success.details.get("junit_prior_identity", {}) if same_head else {}
    return failure.fields["name"] == success.fields["name"] and (
        failure.key == success.key
        or (
            app is not None
            and app == success.details.get("app_id", prior.get("app_id"))
            and (
                not same_head
                or (
                    suite is not None
                    and suite == success.details.get("suite_id", prior.get("suite_id"))
                )
            )
        )
    )


def _later_check(failure: GitHubRecord, success: GitHubRecord) -> bool:
    earlier = failure.details.get("completed_at")
    later = success.details.get("completed_at")
    if earlier is not None and later is not None:
        return later > earlier or (later == earlier and success.fields["id"] > failure.fields["id"])
    # An identical check ID in the durable prior-failure history also proves an observed
    # failure-to-success transition. Distinct runs need completion times to prove order.
    return success.key == failure.key


def same_head_recovery(failure: GitHubRecord, success: GitHubRecord) -> bool:
    return (
        failure.fields["head_sha"] == success.fields["head_sha"]
        and _same_check(failure, success)
        and _later_check(failure, success)
    )


def _junit_unresolved(check: GitHubRecord) -> bool:
    # An unreadable report is final but still unknown: it proves nothing either way.
    return check.details.get("junit_state") in (*JUNIT_OPEN_STATES, "unreadable")


def _junit_recovery_evidence(check: GitHubRecord) -> bool:
    return check.details.get("junit_evidence") is True or _junit_unresolved(check)


def _same_head_requires_test_pass(failure: GitHubRecord, successes: Iterable[GitHubRecord]) -> bool:
    return _junit_recovery_evidence(failure) or any(
        _junit_recovery_evidence(success) and same_head_recovery(failure, success)
        for success in successes
    )


def has_test_identity(path: str, test_id: str) -> bool:
    return bool(path and test_id) and all(part not in {"", ".", ".."} for part in path.split("/"))


def in_workflow_folder(path: str) -> bool:
    return path.startswith(".github/")


# What a failure annotation is. The adapter keeps the title of every one as its test id, so a
# linter's title ("ruff (F401)") is stored like a test's. This one classifier, read by red main
# and by the flake rules alike, says which are tests; they differ only in what they do with the
# unconfirmed ones.
TEST = "test"  # the title is a test id, or a test source also names this path and title
UNCONFIRMED = "unconfirmed"  # a title nothing confirms: a rule, or a bare test name
NOT_A_TEST = "not_a_test"  # no title, no usable path, or the workflow's own annotation
# Test ids as runners spell them: pytest node ids and JUnit's ``classname::name`` (this project's
# own convention), vitest's ``file > suite > test`` and jest's ``suite \u203a test`` full names.
TEST_ID_SEPARATORS = ("::", " > ", " \u203a ")


# The path of a workflow command that names no file: the runner's and the job's own channel.
WORKFLOW_CHANNEL = ".github"


def _names_test(annotation: dict[str, str]) -> bool:
    path = annotation["path"]
    return path != WORKFLOW_CHANNEL and has_test_identity(path, annotation["test_id"])


def _states_reason(annotation: dict[str, str]) -> bool:
    """Whether the job titled a message of its own on the workflow channel, such as a gate's
    refusal. The runner's own messages there have no title, and say only that a job failed."""
    return annotation["path"] == WORKFLOW_CHANNEL and bool(annotation["test_id"])


def classify_annotation(path: str, test_id: str, *, confirmed: bool = False) -> str:
    """Whether a failure annotation names a test.

    ``confirmed`` says that a source which names tests, such as a JUnit report, a passing-test
    notice or a failing test in the job's log, also names this path and title.
    """
    if not has_test_identity(path, test_id) or path == WORKFLOW_CHANNEL or in_workflow_folder(path):
        return NOT_A_TEST
    if confirmed or any(separator in test_id for separator in TEST_ID_SEPARATORS):
        return TEST
    return UNCONFIRMED


@dataclass(frozen=True)
class Candidate:
    failure: GitHubRecord
    pattern: str
    evidence: dict[str, str] | None
    success: GitHubRecord | None = None
    number: int | None = None


def _candidates(
    failure: GitHubRecord,
    success: GitHubRecord | None,
    *,
    number: int | None = None,
    changed_paths: set[str] | None = None,
    require_test_pass: bool = False,
) -> tuple[tuple[Candidate, ...], bool]:
    read: list[dict[str, str]] | None = failure.details.get("annotations")
    # An unresolved JUnit read once discarded the annotations it was to complete. Without one,
    # they could not be read at all, and nothing is known of the failure.
    if read is None and not _junit_unresolved(failure):
        return (), False
    annotations = read or []
    same_head = success is not None and failure.fields["head_sha"] == success.fields["head_sha"]
    if same_head:
        pattern = "same_head_pass"
    elif changed_paths is not None:
        pattern = "pr_unchanged_test" if number is not None else "main_unchanged_test_pass"
    else:
        return (), False
    if not any(_names_test(annotation) for annotation in annotations):
        # With no test to speak of, only the check's own failure and pass on one head are left.
        if (
            success is None
            or not same_head
            or not failure.details.get("run_url")
            or any(_states_reason(annotation) for annotation in annotations)
        ):
            return (), False
        # A candidate is advice; a main flake proof lets main read green. Only an empty failure
        # report that JUnit has nothing left to add to is proof.
        proven = not (annotations or _junit_unresolved(failure) or _junit_unresolved(success))
        return (Candidate(failure, pattern, None, success, number),), proven
    named_passed: set[tuple[str, str]] = (
        {(test["path"], test["test_id"]) for test in success.details.get("passed_tests", [])}
        if success is not None
        else set()
    )
    passed_tests: set[tuple[str, str]] | None = (
        named_passed
        if success is not None
        and (
            not same_head
            or require_test_pass
            or _junit_recovery_evidence(failure)
            or _junit_recovery_evidence(success)
        )
        else None
    )
    result: list[Candidate] = []
    for annotation in annotations:
        path = annotation["path"]
        if not _names_test(annotation):
            continue
        if not same_head and (
            changed_paths is None or path in changed_paths or in_workflow_folder(path)
        ):
            continue
        if passed_tests is not None and (path, annotation["test_id"]) not in passed_tests:
            continue
        # Every candidate opens as it always did; the identity says how sure the test is.
        # A passing-test notice or JUnit report that names the same path and title confirms it.
        confirmed = (path, annotation["test_id"]) in named_passed
        identity = classify_annotation(path, annotation["test_id"], confirmed=confirmed)
        result.append(
            Candidate(failure, pattern, {**annotation, "test_identity": identity}, success, number)
        )
    return tuple(result), len(result) == len(annotations)


def _opens_now(context: dict[str, Any], ignored: frozenset[str]) -> bool:
    """Whether the current rules would open a candidate with this item's evidence."""
    pattern = context.get("pattern")
    if pattern != "main_unchanged_test_pass" and context.get("check_name") in ignored:
        return False
    path = context.get("path")
    if path is None:
        return True
    if path == WORKFLOW_CHANNEL:
        return False
    return pattern == "same_head_pass" or not in_workflow_folder(path)


async def retire_flake_candidates(uow: UnitOfWork, ignored_checks: Iterable[str]) -> None:
    """Close the open candidates that an earlier version, or an earlier setting, opened and the
    current rules would not."""
    ignored = frozenset(ignored_checks)
    for subject in sorted(await uow.active_item_subjects(FLAKE_CANDIDATE)):
        item = await uow.active_item(FLAKE_CANDIDATE, subject)
        if item is not None and not _opens_now(item.context, ignored):
            await uow.retire_item(FLAKE_CANDIDATE, subject)


def _test_key(evidence: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps([evidence["path"], evidence["test_id"]]).encode()).hexdigest()


async def _record_candidates(
    uow: UnitOfWork, repository: str, candidates: tuple[Candidate, ...]
) -> None:
    for candidate in candidates:
        failure = candidate.failure
        head, check_id = failure.fields["head_sha"], failure.fields["id"]
        fields: dict[str, Any] = {
            "repository": repository,
            "head_sha": head,
            "check_id": check_id,
            "check_name": failure.fields["name"],
            "pattern": candidate.pattern,
        }
        if url := failure.details.get("run_url"):
            fields["run_url"] = url
        identity = _failure_key(repository, head, check_id)
        excerpt = ""
        if candidate.evidence is not None:
            # A check-level candidate already represents this failure, including after ack.
            if await uow.find_event(SOURCE, FLAKE_EVENT, identity) is not None:
                continue
            path, test_id = candidate.evidence["path"], candidate.evidence["test_id"]
            identity = f"{identity}:{_test_key(candidate.evidence)}"
            fields.update(path=path, test_id=test_id)
            if "test_identity" in candidate.evidence:
                fields["test_identity"] = candidate.evidence["test_identity"]
            excerpt = candidate.evidence["excerpt"]
        if candidate.number is not None:
            fields["number"] = candidate.number
        if candidate.success is not None:
            fields.update(
                success_head_sha=candidate.success.fields["head_sha"],
                success_check_id=candidate.success.fields["id"],
            )
        recorded = await uow.append(NewEvent(SOURCE, FLAKE_EVENT, identity, fields, excerpt))
        if recorded.created:
            await uow.raise_item(FLAKE_CANDIDATE, identity, "clerk", {**fields, "excerpt": excerpt})


def _job_execution(failure: GitHubRecord, job: dict[str, Any]) -> tuple[Any, ...] | None:
    start, end, runner = (job.get(key) for key in ("started_at", "completed_at", "runner_id"))
    if start is None or end is None or end < start or runner is None:
        return None
    return (
        failure.fields["head_sha"],
        job["run_id"],
        failure.fields["name"],
        start,
        end,
        runner,
    )


ROLLUP_STEP_NAMES = frozenset({"check job results", "check matrix results", "check ci results"})
ROLLUP_JOB_NAMES = frozenset({"ci checks", "roll-up", "rollup"})
# Steps GitHub adds to a job around the steps the workflow declares.
_RUNNER_STEPS = frozenset(
    {"set up job", "complete job", "initialize containers", "stop containers"}
)


def _runner_steps(steps: list[dict[str, Any]]) -> list[bool]:
    """Which steps GitHub added: its fixed ones, and an action's ``Pre X`` and ``Post X``, named
    after the action's own step ``X`` later or earlier in the job. A step the workflow itself
    names "Post results" is its own."""
    folded = [
        name.casefold() if isinstance(name := step.get("name"), str) else "" for step in steps
    ]
    added: list[bool] = []
    for index, name in enumerate(folded):
        prefix, _, rest = name.partition(" ")
        added.append(
            name in _RUNNER_STEPS
            or (prefix == "post" and rest in folded[:index])
            or (prefix == "pre" and rest in folded[index + 1 :])
        )
    return added


def job_checks_dependencies(steps: Iterable[dict[str, Any]]) -> bool | None:
    """Whether a failed Actions job's steps show it only checks the jobs it needs.

    True: every failed step has a known roll-up name, or the job ran exactly one step of its
    own, besides the steps GitHub adds, and that step failed. False: a step GitHub adds failed,
    which a job name must not hide. None: no failed step is known, or the steps do not settle
    it, and the job's name decides (``is_rollup_job``).
    """
    listed = list(steps)
    added = _runner_steps(listed)
    ran = [
        (step, runner)
        for step, runner in zip(listed, added, strict=True)
        if step.get("conclusion") not in (None, "skipped")
    ]
    failed = [(step, runner) for step, runner in ran if step.get("conclusion") == "failure"]
    if not failed:
        return None
    if not all(isinstance(step.get("name"), str) for step, _ in failed):
        return None
    if any(runner for _, runner in failed):
        return False
    if all(step["name"].casefold() in ROLLUP_STEP_NAMES for step, _ in failed):
        return True
    own = [step for step, runner in ran if not runner]
    return True if len(failed) == 1 and own == [failed[0][0]] else None


def is_rollup_job(check_name: str, dependency_check: bool | None) -> bool:
    """A roll-up by its steps, or by its name when the steps do not say (see
    ``job_checks_dependencies``). False is never a roll-up: a failed step GitHub adds, or, in a
    row a 0.4.4 poll stored, any failed step outside the fixed roll-up step names."""
    name = check_name.rsplit(" / ", 1)[-1].casefold()
    return dependency_check is True or (dependency_check is None and name in ROLLUP_JOB_NAMES)


def _is_rollup(failure: GitHubRecord, job: dict[str, Any]) -> bool:
    annotations: list[dict[str, str]] = failure.details.get("annotations") or []
    return (
        is_rollup_job(failure.fields["name"], job.get("checks_dependencies"))
        and failure.fields.get("conclusion") == "failure"
        and len(annotations) == 1
        and annotations[0]["path"] == WORKFLOW_CHANNEL
        and not annotations[0]["test_id"]
        and is_exit_status(annotations[0]["excerpt"])
    )


async def _candidate_was_recorded(
    uow: UnitOfWork, repository: str, failure: GitHubRecord, candidates: tuple[Candidate, ...]
) -> bool:
    key = _failure_key(repository, failure.fields["head_sha"], failure.fields["id"])
    if await uow.find_event(SOURCE, FLAKE_EVENT, key) is not None:
        return True
    for candidate in candidates:
        if (
            candidate.evidence is not None
            and await uow.find_event(SOURCE, FLAKE_EVENT, f"{key}:{_test_key(candidate.evidence)}")
            is not None
        ):
            return True
    return False


async def record_same_head(
    uow: UnitOfWork,
    repository: str,
    checks: GitHubResource,
    *,
    ignored_checks: Iterable[str] = (),
) -> None:
    if not checks.complete:
        return
    ignored = frozenset(ignored_checks)
    successes = [check for check in checks.records if _is_success(check)]
    pending: list[tuple[GitHubRecord, tuple[Candidate, ...]]] = []
    for failure in prior_check_failures(checks):
        if failure.fields["name"] in ignored:
            continue
        require_test_pass = _same_head_requires_test_pass(failure, successes)
        by_test: dict[tuple[str, str] | None, Candidate] = {}
        for success in successes:
            if not same_head_recovery(failure, success):
                continue
            candidates, fully_proven = _candidates(
                failure, success, require_test_pass=require_test_pass
            )
            for candidate in candidates:
                evidence = candidate.evidence
                test = (evidence["path"], evidence["test_id"]) if evidence is not None else None
                by_test.setdefault(test, candidate)
            if fully_proven:
                break
        if by_test:
            pending.append((failure, tuple(by_test.values())))
    attempts: dict[tuple[Any, ...], set[int]] = {}
    preferred: dict[tuple[Any, ...], tuple[int, int]] = {}
    sources: dict[tuple[int, int], set[str]] = {}
    for failure, candidates in pending:
        if job := failure.details.get("actions_job"):
            if (execution := _job_execution(failure, job)) is not None:
                attempts.setdefault(execution, set()).add(job["attempt"])
                named = any(candidate.evidence is not None for candidate in candidates)
                rank = (0 if named else 1, job["attempt"])
                preferred[execution] = min(preferred.get(execution, rank), rank)
            # A roll-up with no failed predecessor cannot be left out, so its candidate opens
            # and accounts for it: a one-step job that failed on its own is such a job.
            if not _is_rollup(failure, job) or not job.get("preceding_failures"):
                sources.setdefault((job["run_id"], job["attempt"]), set()).add(failure.key)
    # If attribution arrived late, keep the check ID already used for this execution.
    recorded: dict[tuple[Any, ...], int] = {}
    for failure, candidates in pending:
        if (
            (job := failure.details.get("actions_job"))
            and (execution := _job_execution(failure, job)) is not None
            and len(attempts[execution]) > 1
            and await _candidate_was_recorded(uow, repository, failure, candidates)
        ):
            recorded[execution] = min(recorded.get(execution, job["attempt"]), job["attempt"])
    for failure, candidates in pending:
        if job := failure.details.get("actions_job"):
            execution = _job_execution(failure, job)
            if (
                execution is not None
                and recorded.get(execution, preferred[execution][1]) != job["attempt"]
            ):
                continue
            earlier: list[str | None] = job.get("preceding_failures", [])
            accounted_for = sources.get((job["run_id"], job["attempt"]), set())
            if earlier and accounted_for.issuperset(earlier) and _is_rollup(failure, job):
                continue
        await _record_candidates(uow, repository, candidates)


async def record_pull_flakes(
    uow: UnitOfWork,
    repository: str,
    pull: PullRequest,
    checks: GitHubResource,
    files: GitHubResource,
    *,
    ignored_checks: Iterable[str] = (),
) -> None:
    if not checks.complete or not files.complete:
        return
    ignored = frozenset(ignored_checks)
    current = await uow.pull_request(repository, pull.number)
    if (
        current is None
        or not current.complete
        or current.state != "open"
        or (current.head_sha, current.version, current.updated_at)
        != (pull.head_sha, pull.version, pull.updated_at)
        or (current.head_sha, current.version, current.updated_at)
        != (
            files.attributes.get("head_sha"),
            files.attributes.get("pull_version"),
            files.attributes.get("pull_updated_at"),
        )
        or not files.attributes.get("base_ref")
        or not files.attributes.get("base_sha")
    ):
        return
    paths: set[str] = set()
    for record in files.records:
        row = record.fields
        if row["status"] == "renamed" and not row.get("previous_path"):
            return
        paths.update(row[key] for key in ("path", "previous_path") if key in row)
    for failure in checks.records:
        if (
            is_failure(failure)
            and failure.fields["head_sha"] == pull.head_sha
            and failure.fields["name"] not in ignored
        ):
            candidates, _ = _candidates(failure, None, number=pull.number, changed_paths=paths)
            await _record_candidates(uow, repository, candidates)


def main_runs(
    main: GitHubResource | None, *, limit: int = MAX_MAIN_RUNS
) -> tuple[GitHubRecord, ...]:
    if main is None or not main.complete:
        return ()
    runs = tuple(
        run
        for run in main.records
        if run.details.get("main_branch_run") is True
        and "workflow_id" in run.details
        and run.fields["status"] == "completed"
        and any("check_run_id" in job for job in run.fields["jobs"])
    )[:limit]
    workflows_with_failed_jobs = {
        run.details["workflow_id"] for run in runs if _unique_job_links(run, FAILURES)
    }
    return tuple(run for run in runs if run.details["workflow_id"] in workflows_with_failed_jobs)


def _unique_job_links(run: GitHubRecord, conclusions: set[str]) -> dict[str, int]:
    jobs: list[dict[str, Any]] = run.fields["jobs"]
    counts = Counter(job["name"] for job in jobs)
    return {
        job["name"]: job["check_run_id"]
        for job in jobs
        if counts[job["name"]] == 1
        and "check_run_id" in job
        and job["status"] == "completed"
        and job.get("conclusion") in conclusions
    }


def main_recovery_check_ids(runs: tuple[GitHubRecord, ...]) -> dict[str, set[int]]:
    """Find successful main jobs with an earlier failed job in the same workflow."""
    earlier_failures: dict[int, set[str]] = {}
    recoveries: dict[str, set[int]] = {}
    for run in reversed(runs):
        names = earlier_failures.setdefault(run.details["workflow_id"], set())
        matching = {
            identifier
            for name, identifier in _unique_job_links(run, {"success"}).items()
            if name in names
        }
        if matching:
            recoveries.setdefault(run.fields["head_sha"], set()).update(matching)
        names.update(_unique_job_links(run, FAILURES))
    return recoveries


@dataclass(frozen=True)
class MainPair:
    failure: GitHubRecord
    success: GitHubRecord
    require_test_pass: bool = False

    @property
    def base(self) -> str:
        return self.failure.fields["head_sha"]

    @property
    def head(self) -> str:
        return self.success.fields["head_sha"]


def main_pairs(
    runs: tuple[GitHubRecord, ...], checks: dict[str, GitHubResource]
) -> tuple[MainPair, ...]:
    pairs: list[MainPair] = []
    for index, run in enumerate(runs):
        observed = checks.get(run.fields["head_sha"])
        if observed is None or not observed.complete:
            continue
        failures = {row.fields["id"]: row for row in prior_check_failures(observed)}
        failed_jobs = _unique_job_links(run, FAILURES)
        for newer in runs[:index]:
            if newer.details["workflow_id"] != run.details["workflow_id"]:
                continue
            passed = checks.get(newer.fields["head_sha"])
            if passed is None or not passed.complete:
                continue
            successes = {
                check.fields["id"]: check for check in passed.records if _is_success(check)
            }
            passed_jobs = _unique_job_links(newer, {"success"})
            for name, identifier in failed_jobs.items():
                failure = failures.get(identifier)
                success = successes.get(passed_jobs.get(name))
                if failure is None or success is None:
                    continue
                if run.fields["head_sha"] != newer.fields["head_sha"] and not failure.details.get(
                    "annotations"
                ):
                    continue
                if _same_check(failure, success) and _later_check(failure, success):
                    require_test_pass = failure.fields["head_sha"] == success.fields[
                        "head_sha"
                    ] and _same_head_requires_test_pass(failure, successes.values())
                    pairs.append(MainPair(failure, success, require_test_pass))
    return tuple(pairs)


async def record_main_flakes(
    uow: UnitOfWork,
    repository: str,
    pair: MainPair,
    comparison: GitHubResource | None,
    *,
    ignored_checks: Iterable[str] = (),
    record_same_head_candidate: bool = True,
) -> None:
    paths: set[str] | None = None
    if pair.base != pair.head:
        if comparison is None or not comparison.complete:
            return
        paths = set(comparison.attributes["paths"])
    candidates, fully_proven = _candidates(
        pair.failure,
        pair.success,
        changed_paths=paths,
        require_test_pass=pair.require_test_pass,
    )
    if pair.base == pair.head and (
        not record_same_head_candidate or pair.failure.fields["name"] in frozenset(ignored_checks)
    ):
        # The check-list writer handles same-head candidates. Main still needs per-check proof.
        candidates = ()
    await _record_candidates(uow, repository, candidates)
    if fully_proven:
        check_id = pair.failure.fields["id"]
        proof = await uow.append(
            NewEvent(
                SOURCE,
                MAIN_FLAKE_EVENT,
                _failure_key(repository, pair.base, check_id),
                {"repository": repository, "head_sha": pair.base, "check_id": check_id},
            )
        )
        if proof.created:
            uow.all_merge_pulls = True
