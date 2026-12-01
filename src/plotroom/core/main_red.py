"""One item when main's latest completed CI run goes red: the run, failing jobs, tests, excerpts.

It builds on epic 4: the run comes from the same ``main_ci`` projection the merge gate reads, a
failing job that the flake rules proved a flake is not reported, and the tests come from the
check evidence (annotations or JUnit) the poller already keeps for the run's head.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from plotroom.core.events import FieldSpec, NewEvent
from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.merge_flakes import FAILURES, main_check_is_flake
from plotroom.core.next_items import ItemKind

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork

MAIN_RED = "main_red"
MAIN_RED_REPORTED = "core.main_red_reported"
JOB_LOGS = "job_logs"  # one resource per job id: the kept log text
MAIN_RED_FIELDS = (
    FieldSpec("repository", "str"),
    FieldSpec("run", "int"),
    FieldSpec("attempt", "int"),
    FieldSpec("head_sha", "str"),
)
MAIN_RED_ITEM = ItemKind(
    MAIN_RED,
    5,
    True,
    (
        "Read each failing job's log with ci_log(job=...)",
        "Fix main or start a lane for the fix; the merge gate refuses while main is red",
    ),
)
EXCERPT_LINES = 3
EXCERPT_LINE_WIDTH = 200
MAX_JOBS = 10
MAX_TESTS_PER_JOB = 20
MAX_LOG_CHARS = 256 * 1024
_PENDING = {"cancelled", "skipped"}


def excerpt(text: str, *, tail: bool = False) -> str:
    """Three lines, each cut to a fixed width. ``tail`` takes the last lines, not the first."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    chosen = lines[-EXCERPT_LINES:] if tail else lines[:EXCERPT_LINES]
    return "\n".join(line[:EXCERPT_LINE_WIDTH] for line in chosen)


def latest_red_run(main_ci: GitHubResource | None) -> GitHubRecord | None:
    """The newest usable completed run, when it failed; None when it passed or is unreadable."""
    if main_ci is None or not main_ci.complete:
        return None
    for run in main_ci.records:
        if run.kind != "workflow_run" or run.fields.get("status") != "completed":
            continue
        conclusion = run.fields.get("conclusion")
        if conclusion in _PENDING:
            continue
        return run if conclusion in {*FAILURES, "startup_failure"} else None
    return None


def run_is_green(main_ci: GitHubResource | None) -> bool:
    if main_ci is None or not main_ci.complete:
        return False
    for run in main_ci.records:
        if run.kind != "workflow_run" or run.fields.get("status") != "completed":
            continue
        if run.fields.get("conclusion") in _PENDING:
            continue
        return run.fields.get("conclusion") == "success"
    return False


def run_key(run: GitHubRecord) -> str:
    return f"{run.fields['id']}/{run.fields['attempt']}"


def failing_jobs(run: GitHubRecord) -> list[dict[str, Any]] | None:
    """The run's failed jobs; None until its job list is complete."""
    if run.details.get("jobs_complete") is not True:
        return None
    return [
        job
        for job in run.fields.get("jobs", [])
        if job.get("status") == "completed" and job.get("conclusion") in FAILURES
    ]


def job_report(
    job: dict[str, Any], checks: GitHubResource | None, log: dict[str, Any] | None
) -> dict[str, Any]:
    """One failing job: its tests with three-line excerpts, and a log excerpt when no tests."""
    report: dict[str, Any] = {
        "id": job["id"],
        "name": job["name"],
        "conclusion": job["conclusion"],
        "log_kept": log is not None,
    }
    tests: list[dict[str, Any]] = []
    check_id = job.get("check_run_id")
    if checks is not None and check_id is not None:
        for check in checks.records:
            if check.fields.get("id") == check_id:
                for entry in check.details.get("annotations", []):
                    tests.append(
                        {
                            "path": entry["path"],
                            "test": entry["test_id"],
                            "excerpt": excerpt(str(entry.get("excerpt", ""))),
                        }
                    )
    if tests:
        report["tests"] = tests[:MAX_TESTS_PER_JOB]
        if len(tests) > MAX_TESTS_PER_JOB:
            report["tests_omitted"] = len(tests) - MAX_TESTS_PER_JOB
    elif log is not None:
        report["log_excerpt"] = excerpt(log["text"], tail=True)
    return report


async def _all_flakes(
    uow: UnitOfWork, repository: str, head: str, jobs: list[dict[str, Any]]
) -> bool:
    """True when every failing job is linked to a check the flake rules proved a flake."""
    for job in jobs:
        check_id = job.get("check_run_id")
        if check_id is None or not await main_check_is_flake(uow, repository, head, check_id):
            return False
    return True


async def report_red_main(
    uow: UnitOfWork,
    repository: str,
    main_ci: GitHubResource | None,
    checks: GitHubResource | None,
    logs: dict[int, dict[str, Any]],
) -> None:
    """Open, update or clear the one red-main item. Idempotent for a run already reported."""
    run = latest_red_run(main_ci)
    if run is None:
        if run_is_green(main_ci):
            for subject in await uow.active_item_subjects(MAIN_RED):
                await uow.clear_item(MAIN_RED, subject)
        return
    key = run_key(run)
    for subject in await uow.active_item_subjects(MAIN_RED):
        if subject != key:
            await uow.clear_item(MAIN_RED, subject)  # a newer run supersedes it
    jobs = failing_jobs(run)
    if jobs is None:
        return
    head = run.fields["head_sha"]
    if jobs and await _all_flakes(uow, repository, head, jobs):
        return
    reported = await uow.find_event("core", MAIN_RED_REPORTED, f"{repository}:{key}")
    active = await uow.active_item(MAIN_RED, key)
    if reported is not None and active is None:
        return  # reported and since acknowledged: later evidence does not reopen it
    context = {
        "repository": repository,
        "run": run.fields["id"],
        "attempt": run.fields["attempt"],
        "head_sha": head,
        "conclusion": run.fields["conclusion"],
        "jobs": [job_report(job, checks, logs.get(job["id"])) for job in jobs[:MAX_JOBS]],
    }
    if len(jobs) > MAX_JOBS:
        context["jobs_omitted"] = len(jobs) - MAX_JOBS
    if reported is None:
        await uow.append(
            NewEvent(
                "core",
                MAIN_RED_REPORTED,
                f"{repository}:{key}",
                {
                    "repository": repository,
                    "run": run.fields["id"],
                    "attempt": run.fields["attempt"],
                    "head_sha": head,
                },
                f"main is red: run {key}",
            )
        )
    await uow.raise_item(MAIN_RED, key, "orchestrator", context)
