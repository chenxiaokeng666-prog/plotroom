"""One item when main's latest completed CI run goes red: the run, failing jobs, tests, excerpts.

It builds on epic 4. The deciding run is the one the merge gate's main verdict names, so a red
run whose failures are all proven flakes is not reported and an older red run still is. The tests
come from the check evidence (annotations or JUnit) the poller already keeps for the run's head.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from plotroom.core.events import FieldSpec, NewEvent
from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.merge_flakes import FAILURES
from plotroom.core.merge_gate import (
    GatePolicy,
    GateSnapshot,
    MainVerdict,
    determine_main_verdict,
    read_main_flakes,
)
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
MAIN_RED_CLEARED = "core.main_red_cleared"
MAIN_RED_CLEARED_FIELDS = (FieldSpec("repository", "str"), FieldSpec("subject", "str"))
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


def excerpt(text: str, *, tail: bool = False) -> str:
    """Three lines, each cut to a fixed width. ``tail`` takes the last lines, not the first."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    chosen = lines[-EXCERPT_LINES:] if tail else lines[:EXCERPT_LINES]
    return "\n".join(line[:EXCERPT_LINE_WIDTH] for line in chosen)


def run_key(run: GitHubRecord) -> str:
    return f"{run.fields['id']}/{run.fields['attempt']}"


async def _episode(uow: UnitOfWork, repository: str, key: str) -> int:
    """How many times Plotroom cleared this run's item itself.

    A run's report is one per episode. Clearing because the verdict moved on ends the episode,
    so the run reports again if it decides the gate again; an acknowledgment does not.
    """
    episode = 0
    while await uow.find_event("core", MAIN_RED_CLEARED, f"{repository}:{key}:{episode}"):
        episode += 1
    return episode


async def _clear_automatically(uow: UnitOfWork, repository: str, subject: str) -> None:
    episode = await _episode(uow, repository, subject)
    await uow.append(
        NewEvent(
            "core",
            MAIN_RED_CLEARED,
            f"{repository}:{subject}:{episode}",
            {"repository": repository, "subject": subject},
        )
    )
    await uow.clear_item(MAIN_RED, subject)


async def decide_main(
    uow: UnitOfWork, repository: str, main_ci: GitHubResource | None, policy: GatePolicy
) -> tuple[MainVerdict, frozenset[tuple[str, int]]]:
    """The merge gate's main verdict, and the failed checks the flake rules proved flakes."""
    flakes = await read_main_flakes(uow, repository, main_ci)
    snapshot = GateSnapshot(None, None, main_ci=main_ci, main_flakes=flakes)
    return determine_main_verdict(snapshot, policy, uow.now()), flakes


def failing_jobs(
    run: GitHubRecord, flakes: frozenset[tuple[str, int]]
) -> list[dict[str, Any]] | None:
    """The run's failed jobs that are not proven flakes; None until its job list is complete.

    A run that failed to start has no jobs to list.
    """
    if run.fields.get("conclusion") == "startup_failure":
        return []
    if run.details.get("jobs_complete") is not True:
        return None
    head = run.fields["head_sha"]
    return [
        job
        for job in run.fields.get("jobs", [])
        if job.get("status") == "completed"
        and job.get("conclusion") in FAILURES
        and (head, job.get("check_run_id")) not in flakes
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


async def report_red_main(
    uow: UnitOfWork,
    repository: str,
    main_ci: GitHubResource | None,
    policy: GatePolicy,
    checks: GitHubResource | None,
    logs: dict[int, dict[str, Any]],
) -> None:
    """Open, update or clear the one red-main item. Idempotent for a run already reported."""
    verdict, flakes = await decide_main(uow, repository, main_ci, policy)
    run = verdict.run
    if verdict.kind in ("green", "none"):  # none: every failure is a proven flake
        for subject in await uow.active_item_subjects(MAIN_RED):
            await _clear_automatically(uow, repository, subject)
        return
    if verdict.kind != "red" or run is None:
        return  # no usable verdict: leave any open item as it is
    key = run_key(run)
    for subject in await uow.active_item_subjects(MAIN_RED):
        if subject != key:
            await _clear_automatically(uow, repository, subject)  # the verdict moved on
    jobs = failing_jobs(run, flakes)
    if jobs is None:
        return
    head = run.fields["head_sha"]
    report_id = f"{repository}:{key}:{await _episode(uow, repository, key)}"
    reported = await uow.find_event("core", MAIN_RED_REPORTED, report_id)
    active = await uow.active_item(MAIN_RED, key)
    if reported is not None and (active is None or active.state != "open"):
        return  # reported and since acknowledged (snoozed): later evidence does not reopen it
    context: dict[str, Any] = {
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
                report_id,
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
