"""One item when main's latest completed CI run goes red: the run, failing jobs, tests, excerpts.

A second item says when the tip has no completed CI verdict because its run was canceled.

It builds on epic 4. The deciding run is the one the merge gate's main verdict names, so a red
run whose failures are all proven flakes is not reported and an older red run still is. The tests
come from the check evidence (annotations or JUnit) the poller already keeps for the run's head.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from plotroom.core.events import FieldSpec, NewEvent
from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.job_failure import Failure, block_end, is_exit_status, locate_failure, log_lines
from plotroom.core.merge_flakes import FAILURES, TEST, classify_annotation
from plotroom.core.merge_gate import (
    POLL_CYCLE,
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
        'Read a failing job\'s log at its failure with ci_log(job=..., at="failure")',
        "Fix main or start a lane for the fix; the merge gate refuses while main is red",
    ),
)
MAIN_UNVERIFIED = "main_unverified"
MAIN_UNVERIFIED_ITEM = ItemKind(
    MAIN_UNVERIFIED,
    5,
    True,
    ("Rerun the canceled CI run of main's tip; main is not green until a run of it completes",),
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


def log_excerpt(text: str) -> str:
    """Three lines from where the log shows the job failed, never its post-job cleanup.

    The failing step's first error line starts it. A log with no recognizable failure gives the
    last lines before Actions' cleanup; a log that is only cleanup gives nothing.
    """
    return _excerpt_from(log_lines(text), locate_failure(text))


def _excerpt_from(lines: list[str], failure: Failure | None) -> str:
    """``log_excerpt`` for a log already read, so its caller locates the failure once."""
    if failure is not None:
        return excerpt("\n".join(lines[failure.line : block_end(lines, failure)]))
    if "Post job cleanup." in lines:
        lines = lines[: lines.index("Post job cleanup.")]
    return excerpt("\n".join(lines), tail=True)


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
    snapshot = GateSnapshot(
        None,
        None,
        main_ci=main_ci,
        main_flakes=flakes,
        poll_cycle=await uow.github_resource(repository, POLL_CYCLE, ""),
    )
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


# A test id as Node's spec reporter and Playwright print it: file:line:col, U+203A, then the name.
_LOCATED_TEST = re.compile(r"^(?:\[[^\]]+\] \u203a )?(.+):\d+:\d+ \u203a (.+)$")


def _in_log(path: str, title: str, logged: tuple[str, ...]) -> bool:
    """Whether the log's failing tests include the one this annotation names.

    A runner's test id starts with the file the annotation sits on, so a bare title confirms only
    with that file: ``test_y`` on ``tests/test_x.py`` matches ``tests/test_x.py::test_y`` and
    ``tests/test_x.py::TestC::test_y``, not the same name in another file. A logged name with no
    file, such as go test's ``--- FAIL: TestFormat``, cannot say which file an annotation is on,
    so it confirms nothing.

    Node and Playwright print ``file:line:col`` and the name, joined by U+203A (Playwright may
    lead with a ``[project]``), and the file may be absolute: it confirms a title when its file
    is the annotation's path, or an absolute path that ends in it.
    """
    if not title:
        return False
    for test in logged:
        if test.startswith(f"{path}::") and test.endswith(f"::{title}"):
            return True
        if (located := _LOCATED_TEST.match(test)) is not None:
            file, name = located.groups()
            file = file.replace("\\", "/")  # a Windows runner prints D:\a\app\math.test.js
            absolute = file.startswith("/") or (len(file) > 2 and file[1:3] == ":/")
            if name == title and (file == path or (absolute and file.endswith(f"/{path}"))):
                return True
    return False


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
    notes: list[dict[str, str]] = []
    other = False  # an annotation that is not a test and is not GitHub's exit status
    # What the log names as failing confirms a bare annotation title, like a JUnit report does.
    failure = locate_failure(log["text"]) if log is not None else None
    step = job.get("failed_step_name") or (failure.step if failure is not None else None)
    if step is not None:
        report["failing_step"] = step
    logged = failure.tests if failure is not None else ()
    check_id = job.get("check_run_id")
    if checks is not None and check_id is not None:
        for check in checks.records:
            if check.fields.get("id") == check_id:
                for entry in check.details.get("annotations", []):
                    message = str(entry.get("excerpt", ""))
                    title = str(entry["test_id"])
                    path = str(entry["path"])
                    kind = classify_annotation(path, title, confirmed=_in_log(path, title, logged))
                    if kind == TEST:
                        tests.append({"path": path, "test": title, "excerpt": excerpt(message)})
                    elif not is_exit_status(message):
                        # GitHub annotates every failed step with its exit status, which names
                        # no test and gives no reason; it must not stand in for the log. Any
                        # other annotation that is not a test, such as a linter's or the
                        # workflow's own, keeps the log in view and, with a message or a title,
                        # is a note that keeps its title.
                        other = True
                        if message or title:
                            note = {"path": path, "excerpt": excerpt(message)}
                            if title:
                                note["title"] = title
                            notes.append(note)
    if tests:
        report["tests"] = tests[:MAX_TESTS_PER_JOB]
        if len(tests) > MAX_TESTS_PER_JOB:
            report["tests_omitted"] = len(tests) - MAX_TESTS_PER_JOB
    if notes:
        report["annotations"] = notes[:MAX_TESTS_PER_JOB]
    if log is not None and (not tests or other):
        report["log_excerpt"] = _excerpt_from(log_lines(log["text"]), failure)
        if failure is not None and failure.tests:
            report["failing_tests"] = list(failure.tests)
    return report


def root_cause(
    jobs: list[dict[str, Any]], logs: dict[int, dict[str, Any]], reports: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The job whose log shows the earliest failure, named only when it is unambiguous.

    The jobs of one run fail together, and the first to fail is the likeliest cause of the
    others. Every listed job needs a located failure with a logged time (a job whose log is not
    kept yet could have failed first), and the earliest must be strictly earliest.
    """
    found: list[tuple[Any, dict[str, Any], Failure]] = []
    for job, report in zip(jobs, reports, strict=True):
        log = logs.get(job["id"])
        failure = locate_failure(log["text"]) if log is not None else None
        if failure is not None and failure.at is not None:
            found.append((failure.at, report, failure))
    found.sort(key=lambda entry: entry[0])
    if len(found) < 2 or len(found) != len(jobs) or found[0][0] == found[1][0]:
        return None
    _, report, failure = found[0]
    cause: dict[str, Any] = {"job": report["id"], "name": report["name"]}
    step = report.get("failing_step", failure.step)
    if step is not None:
        cause["failing_step"] = step
    tests = [entry["test"] for entry in report.get("tests", [])] or list(failure.tests)
    if tests:
        cause["tests"] = tests
    return cause


async def _report_unverified_tip(uow: UnitOfWork, repository: str, verdict: MainVerdict) -> None:
    """Hold one item while the tip's CI was canceled with no verdict.

    Its context holds only what identifies the run: a changed context would reopen an
    acknowledged item.
    """
    run = verdict.unverified
    wanted = run_key(run) if run is not None else None
    for subject in await uow.active_item_subjects(MAIN_UNVERIFIED):
        if subject != wanted:
            await uow.clear_item(MAIN_UNVERIFIED, subject)
    if run is None:
        return
    context = {
        "repository": repository,
        "branch": verdict.branch,
        "run": run.fields["id"],
        "attempt": run.fields["attempt"],
        "head_sha": run.fields["head_sha"],
    }
    await uow.raise_item(MAIN_UNVERIFIED, run_key(run), "orchestrator", context)


async def report_red_main(
    uow: UnitOfWork,
    repository: str,
    main_ci: GitHubResource | None,
    policy: GatePolicy,
    checks: GitHubResource | None,
    logs: dict[int, dict[str, Any]],
) -> None:
    """Open, update or clear the one red-main item. Idempotent for a run already reported.

    The unverified-tip item follows the same verdict.
    """
    verdict, flakes = await decide_main(uow, repository, main_ci, policy)
    run = verdict.run
    if verdict.kind == "unreadable":
        return  # no usable verdict: leave any open item as it is
    await _report_unverified_tip(uow, repository, verdict)
    if verdict.unverified is not None and verdict.kind == "none":
        return  # nothing has shown main fixed, so an open red-main item stays
    if verdict.kind in ("green", "none"):  # none: every failure is a proven flake
        for subject in await uow.active_item_subjects(MAIN_RED):
            await _clear_automatically(uow, repository, subject)
        return
    if run is None:
        return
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
    reports = [job_report(job, checks, logs.get(job["id"])) for job in jobs[:MAX_JOBS]]
    context: dict[str, Any] = {
        "repository": repository,
        "run": run.fields["id"],
        "attempt": run.fields["attempt"],
        "head_sha": head,
        "conclusion": run.fields["conclusion"],
        "jobs": reports,
    }
    if (cause := root_cause(jobs[:MAX_JOBS], logs, reports)) is not None:
        context["root_cause"] = cause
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
