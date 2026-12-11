"""A red main opens one item with the run, failing jobs, tests and excerpts; logs are readable."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github import job_logs as job_logs_module
from plotroom.adapters.github.ci import fetch_main_ci
from plotroom.adapters.github.details import MAX_LOG_ATTEMPTS, GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.envelope import ok
from plotroom.core.events import LedgerError, NewEvent
from plotroom.core.github_projection import CHECKS, MAIN_CI, GitHubRecord, GitHubResource
from plotroom.core.job_failure import locate_failure, log_lines
from plotroom.core.ledger import Ledger
from plotroom.core.main_red import (
    MAIN_RED,
    MAIN_RED_REPORTED,
    MAX_LOG_CHARS,
    job_report,
    log_excerpt,
    root_cause,
)
from plotroom.core.merge_flakes import MAIN_FLAKE_EVENT
from plotroom.core.merge_gate import POLL_CYCLE, GatePolicy
from plotroom.core.snapshot import estimate_tokens, render_job_log, render_next, render_snapshot
from plotroom.core.unit_of_work import UnitOfWork

REPO = "fixture/repo"
API = "https://api.github.com"
NOW = "2026-11-30T12:00:00.000000Z"
HEAD = "a" * 40
LOG_HOST = "https://results-receiver.actions.githubusercontent.com"
OLDER = "b" * 40
UNVERIFIED = "main_unverified"
PASSED = [{"id": 8, "name": "lint", "status": "completed", "conclusion": "success"}]


def run_record(
    conclusion: str, *, run: int = 100, jobs: list[dict[str, Any]] | None = None, head: str = HEAD
) -> GitHubRecord:
    fields = {
        "id": run,
        "status": "completed",
        "conclusion": conclusion,
        "head_sha": head,
        "attempt": 1,
        "jobs": jobs
        if jobs is not None
        else [
            {
                "id": 7,
                "name": "tests",
                "status": "completed",
                "conclusion": "failure",
                "check_run_id": 70,
            },
            {
                "id": 8,
                "name": "lint",
                "status": "completed",
                "conclusion": "success",
                "check_run_id": 80,
            },
        ],
    }
    return GitHubRecord(
        f"{run}/1",
        "workflow_run",
        fields,
        details={"jobs_complete": True, "workflow_id": 5, "created_at": NOW},
    )


def check_record(check_id: int, tests: list[dict[str, str]] | None) -> GitHubRecord:
    details: dict[str, Any] = {} if tests is None else {"annotations": tests}
    return GitHubRecord(
        str(check_id),
        "check_run",
        {
            "id": check_id,
            "name": "tests",
            "status": "completed",
            "conclusion": "failure",
            "head_sha": HEAD,
        },
        details=details,
    )


async def seed(
    ledger: Ledger,
    *runs: GitHubRecord,
    checks: tuple[GitHubRecord, ...] = (),
    as_of: str = NOW,
) -> None:
    async def write(uow: UnitOfWork) -> None:
        await uow.save_github_resource(
            REPO,
            MAIN_CI,
            "",
            GitHubResource(
                runs,
                attributes={"branch": "main", "head_sha": HEAD, "workflow": "ci.yml"},
                as_of=as_of,
            ),
        )
        await uow.save_github_resource(REPO, CHECKS, HEAD, GitHubResource(checks))

    await ledger.run("system", write)


async def build(tmp_path: Path) -> tuple[Ledger, SqliteStore]:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        FixedClock(datetime.fromisoformat(NOW)),
        github_repository=REPO,
        merge_gate_policy=GatePolicy(ci_workflow="ci.yml"),
    )
    ledger.start()
    await ledger.set_github_error(None)
    return ledger, store


def poller(ledger: Ledger, monkeypatch: pytest.MonkeyPatch) -> GitHubDetailPoller:
    async def nothing(_self: GitHubDetailPoller, _client: httpx.AsyncClient, _token: str) -> None:
        return None

    monkeypatch.setattr(GitHubDetailPoller, "_poll_resources", nothing)
    return GitHubDetailPoller(
        ledger,
        FixedClock(datetime.fromisoformat(NOW)),
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
        ci_workflow="ci.yml",
    )


LOG = (
    "\n".join(f"line {n}" for n in range(1, 301))
    + "\nFAILED tests/test_x.py::test_y\nassert 1 == 2"
)


def serve_logs(
    monkeypatch: pytest.MonkeyPatch, seen: list[int], texts: dict[int, str] | None = None
) -> httpx.MockTransport:
    async def tail(url: httpx.URL, keep: int, limit: int) -> tuple[bytes, int]:
        assert url.host == "results-receiver.actions.githubusercontent.com"
        job = int(url.path.rsplit("/", 1)[1])
        body = (texts or {}).get(job, LOG).encode()
        return body[-keep:], len(body)

    monkeypatch.setattr(job_logs_module, "download_tail", tail)

    def handle(request: httpx.Request) -> httpx.Response:
        prefix = f"/repos/{REPO}/actions/jobs/"
        assert request.url.path.startswith(prefix)
        assert request.url.path.endswith("/logs")
        job = int(request.url.path.removeprefix(prefix).removesuffix("/logs"))
        seen.append(job)
        return httpx.Response(302, headers={"Location": f"{LOG_HOST}/logs/{job}"})

    return httpx.MockTransport(handle)


async def items(ledger: Ledger, kind: str = MAIN_RED) -> list[Any]:
    _, rows = await ledger.read_next("orchestrator", 0, 50)
    return [row for row in rows if row.kind == kind]


async def test_red_run_opens_one_item_with_tests_excerpts_and_readable_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        tests = [
            {
                "path": "tests/test_x.py",
                "test_id": "test_x::test_y",
                "excerpt": "l1\nl2\nl3\nl4\nl5",
            },
            {"path": "tests/test_x.py", "test_id": "test_x::test_z", "excerpt": "only one"},
        ]
        await seed(ledger, run_record("failure"), checks=(check_record(70, tests),))
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
            [item] = await items(ledger)
            assert item.subject_ref == "100/1"
            assert item.role == "orchestrator"
            context = item.context
            assert (context["run"], context["attempt"], context["head_sha"]) == (100, 1, HEAD)
            [job] = context["jobs"]
            assert (job["id"], job["name"], job["log_kept"]) == (7, "tests", True)
            assert job["tests"] == [
                {"path": "tests/test_x.py", "test": "test_x::test_y", "excerpt": "l1\nl2\nl3"},
                {"path": "tests/test_x.py", "test": "test_x::test_z", "excerpt": "only one"},
            ]
            events = await ledger.events_after(0, limit=250)
            reported = [event for event in events if event.kind == MAIN_RED_REPORTED]
            assert len(reported) == 1
            before = (item.seq, len(events))
            await poller(ledger, monkeypatch).poll(client)
            [again] = await items(ledger)
            assert (again.seq, len(await ledger.events_after(0, limit=250))) == before
            assert seen == [7]  # the log is kept after one read, not read again

        log = await ledger.read_job_log("orchestrator", 7)
        assert log["truncated"] is False
        first = render_job_log(log, 0, 120)
        pages = [first]
        while "next_offset" in pages[-1]:
            pages.append(render_job_log(log, pages[-1]["next_offset"], 120))
        assert len(pages) > 1
        assert [line for page in pages for line in page["lines"]] == LOG.splitlines()
        with pytest.raises(LedgerError) as denied:
            await ledger.read_job_log("worker:w", 7)
        assert denied.value.code == "forbidden"
        with pytest.raises(LedgerError) as missing:
            await ledger.read_job_log("clerk", 8)
        assert missing.value.code == "not_found"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_job_without_test_evidence_gets_the_log_from_its_first_error_line_as_its_excerpt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        [job] = item.context["jobs"]
        assert "tests" not in job
        assert job["log_excerpt"] == "FAILED tests/test_x.py::test_y\nassert 1 == 2"
        assert job["failing_tests"] == ["tests/test_x.py::test_y"]
    finally:
        await ledger.stop()
        await store.close()


async def test_an_unreadable_log_still_opens_the_item_and_a_later_poll_adds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        down = httpx.MockTransport(lambda _request: httpx.Response(500))
        async with httpx.AsyncClient(transport=down) as client:
            await poller(ledger, monkeypatch).poll(client)
        [first] = await items(ledger)
        assert first.context["jobs"][0]["log_kept"] is False
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
        [second] = await items(ledger)
        assert second.id == first.id
        assert second.context["jobs"][0]["log_kept"] is True
    finally:
        await ledger.stop()
        await store.close()


async def test_green_clears_the_item_and_flakes_and_older_canceled_runs_do_not_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
            assert len(await items(ledger)) == 1
            await seed(ledger, run_record("success", run=101), run_record("failure"))
            await poller(ledger, monkeypatch).poll(client)
            assert await items(ledger) == []

            older = run_record("cancelled", run=102, head=OLDER)
            await seed(ledger, older, run_record("success", run=101))
            await poller(ledger, monkeypatch).poll(client)
            assert await items(ledger) == []

            async def prove_flake(uow: UnitOfWork) -> None:
                await uow.append(
                    NewEvent(
                        "core",
                        MAIN_FLAKE_EVENT,
                        f"{REPO}:{HEAD}:70",
                        {"repository": REPO, "head_sha": HEAD, "check_id": 70},
                    )
                )

            await ledger.run("system", prove_flake)
            await seed(ledger, run_record("failure", run=103))
            await poller(ledger, monkeypatch).poll(client)
            assert await items(ledger) == []
    finally:
        await ledger.stop()
        await store.close()


async def test_a_canceled_tip_run_with_a_failed_job_is_red_and_its_log_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        passed = run_record("success", run=101, head=OLDER)
        await seed(ledger, run_record("cancelled", run=102), passed)
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        assert (item.subject_ref, item.context["conclusion"]) == ("102/1", "cancelled")
        assert [(job["id"], job["log_kept"]) for job in item.context["jobs"]] == [(7, True)]
        assert seen == [7]
        assert (await ledger.read_job_log("orchestrator", 7))["text"] == LOG
        assert await items(ledger, UNVERIFIED) == []  # a red tip has its verdict
    finally:
        await ledger.stop()
        await store.close()


async def test_a_tip_with_only_canceled_runs_says_so_and_leaves_red_main_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        red = run_record("failure", run=100, head=OLDER)
        canceled = run_record("cancelled", run=102, jobs=PASSED)
        passed = run_record("success", run=101, head=OLDER)
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            runner = poller(ledger, monkeypatch)
            await seed(ledger, red)
            await runner.poll(client)
            [opened] = await items(ledger)

            # The older commit is still red: the gate stays red and both items are open.
            await seed(ledger, canceled, red)
            await runner.poll(client)
            assert [item.subject_ref for item in await items(ledger)] == ["100/1"]
            [unverified] = await items(ledger, UNVERIFIED)
            assert unverified.subject_ref == "102/1"
            assert unverified.role == "orchestrator"
            assert unverified.context == {
                "repository": REPO,
                "branch": "main",
                "run": 102,
                "attempt": 1,
                "head_sha": HEAD,
            }

            # An older green does not verify the tip, and does not clear red main either.
            await seed(ledger, canceled, passed)
            await runner.poll(client)
            assert [item.id for item in await items(ledger)] == [opened.id]
            assert [item.id for item in await items(ledger, UNVERIFIED)] == [unverified.id]
            await ledger.execute("orchestrator", "ack", "ack-unverified", {"item": unverified.id})
            await runner.poll(client)
            assert [
                item.id for item in await items(ledger, UNVERIFIED) if item.state == "open"
            ] == []

            # Evidence that cannot be judged leaves both items as they are.
            await seed(ledger, passed, as_of="2026-11-30T11:00:00.000000Z")
            await runner.poll(client)
            assert [item.id for item in await items(ledger)] == [opened.id]
            await seed(ledger, run_record("success", run=103), canceled, passed)
            await runner.poll(client)
            assert await items(ledger) == []
            assert await items(ledger, UNVERIFIED) == []
            await seed(ledger, run_record("cancelled", run=104, jobs=PASSED), passed)
            await runner.poll(client)
            [fresh] = await items(ledger, UNVERIFIED)
            assert (fresh.subject_ref, fresh.state) == ("104/1", "open")
    finally:
        await ledger.stop()
        await store.close()


async def test_a_long_log_keeps_whole_lines_from_its_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    async def tail(_url: httpx.URL, keep: int, _limit: int) -> tuple[bytes, int]:
        assert keep == MAX_LOG_CHARS
        return b"cut-through line\nkept one\nkept two", 5_000_000

    monkeypatch.setattr(job_logs_module, "download_tail", tail)
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(302, headers={"Location": f"{LOG_HOST}/logs/9"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        log = await job_logs_module.fetch_job_log(GitHubReadClient(API, REPO), client, "TOKEN", 9)
    assert log == {"job": 9, "text": "kept one\nkept two", "truncated": True, "bytes": 5_000_000}


async def test_a_log_location_off_github_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(302, headers={"Location": "https://example.invalid/log"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError, match="Untrusted"):
            await job_logs_module.fetch_job_log(GitHubReadClient(API, REPO), client, "TOKEN", 9)


async def test_a_run_that_failed_to_start_is_red_with_no_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("startup_failure", jobs=[]))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        assert item.context["conclusion"] == "startup_failure"
        assert item.context["jobs"] == []
    finally:
        await ledger.stop()
        await store.close()


async def test_a_newest_run_of_only_flakes_leaves_the_older_red_run_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        older = run_record("failure", run=100)
        flaky_jobs = [
            {
                "id": 9,
                "name": "tests",
                "status": "completed",
                "conclusion": "failure",
                "check_run_id": 90,
            }
        ]
        newest = run_record("failure", run=103, jobs=flaky_jobs)

        async def prove_flake(uow: UnitOfWork) -> None:
            await uow.append(
                NewEvent(
                    "core",
                    MAIN_FLAKE_EVENT,
                    f"{REPO}:{HEAD}:90",
                    {"repository": REPO, "head_sha": HEAD, "check_id": 90},
                )
            )

        await ledger.run("system", prove_flake)
        await seed(ledger, newest, older)
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        assert item.subject_ref == "100/1"  # the gate's verdict is still red on the older run
    finally:
        await ledger.stop()
        await store.close()


async def test_stale_run_evidence_reports_nothing_and_leaves_an_open_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
            assert len(await items(ledger)) == 1
            await seed(ledger, run_record("success", run=101), as_of="2026-11-30T11:00:00.000000Z")
            await poller(ledger, monkeypatch).poll(client)
        assert len(await items(ledger)) == 1  # unreadable evidence neither clears nor opens
    finally:
        await ledger.stop()
        await store.close()


async def test_a_red_run_one_slow_cycle_old_is_still_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        # The run was read five minutes ago, as on a repository whose cycle takes that long:
        # older than the 2 minute window, yet within the window the measured cycle earns.
        await seed(ledger, run_record("failure"), as_of="2026-11-30T11:55:00.000000Z")
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
            assert len(await items(ledger)) == 0  # unreadable: no measure yet

            async def measured(uow: UnitOfWork) -> None:
                resource = GitHubResource(
                    (), attributes={"period": 293}, as_of="2026-11-30T11:59:00.000000Z"
                )
                await uow.save_github_resource(REPO, POLL_CYCLE, "", resource)

            await ledger.run("system", measured)
            await poller(ledger, monkeypatch).poll(client)
        assert len(await items(ledger)) == 1
    finally:
        await ledger.stop()
        await store.close()


async def test_log_reads_stop_at_the_poll_budget_and_at_the_attempt_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        calls: list[int] = []
        down = httpx.MockTransport(lambda request: calls.append(1) or httpx.Response(500))
        runner = poller(ledger, monkeypatch)
        async with httpx.AsyncClient(transport=down) as client:
            for _ in range(6):
                await runner.poll(client)
        assert len(calls) == MAX_LOG_ATTEMPTS
        [item] = await items(ledger)
        assert item.context["jobs"][0]["log_kept"] is False
    finally:
        await ledger.stop()
        await store.close()


async def test_an_open_item_clears_when_its_only_failures_are_later_proven_flakes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
            assert len(await items(ledger)) == 1

            async def prove_flake(uow: UnitOfWork) -> None:
                await uow.append(
                    NewEvent(
                        "core",
                        MAIN_FLAKE_EVENT,
                        f"{REPO}:{HEAD}:70",
                        {"repository": REPO, "head_sha": HEAD, "check_id": 70},
                    )
                )

            await ledger.run("system", prove_flake)
            await poller(ledger, monkeypatch).poll(client)
        assert await items(ledger) == []
    finally:
        await ledger.stop()
        await store.close()


def test_a_line_wider_than_a_page_is_paged_in_segments_and_read_back_whole() -> None:
    line = "x" * 5000
    log = {"job": 1, "run": "1/1", "truncated": False, "bytes": 5000, "text": f"{line}\nnext"}
    pages = [render_job_log(log, 0, 700)]
    while "next_offset" in pages[-1]:
        pages.append(render_job_log(log, pages[-1]["next_offset"], 700))
    lines = [text for page in pages for text in page["lines"]]
    assert "".join(lines[:-1]) == line
    assert lines[-1] == "next"


async def test_a_run_reports_again_when_it_decides_the_gate_after_being_superseded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        older = run_record("failure", run=100)
        flaky_jobs = [
            {
                "id": 9,
                "name": "tests",
                "status": "completed",
                "conclusion": "failure",
                "check_run_id": 90,
            }
        ]
        newer = run_record("failure", run=103, jobs=flaky_jobs)
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await seed(ledger, older)
            await poller(ledger, monkeypatch).poll(client)
            assert [i.subject_ref for i in await items(ledger)] == ["100/1"]
            await seed(ledger, newer, older)
            await poller(ledger, monkeypatch).poll(client)
            assert [i.subject_ref for i in await items(ledger)] == ["103/1"]

            async def prove_flake(uow: UnitOfWork) -> None:
                await uow.append(
                    NewEvent(
                        "core",
                        MAIN_FLAKE_EVENT,
                        f"{REPO}:{HEAD}:90",
                        {"repository": REPO, "head_sha": HEAD, "check_id": 90},
                    )
                )

            await ledger.run("system", prove_flake)
            await poller(ledger, monkeypatch).poll(client)
        assert [i.subject_ref for i in await items(ledger)] == ["100/1"]
    finally:
        await ledger.stop()
        await store.close()


async def test_a_rate_limited_log_read_still_reports_the_red_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        limited = httpx.MockTransport(
            lambda _request: httpx.Response(429, headers={"Retry-After": "60"})
        )
        async with httpx.AsyncClient(transport=limited) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        assert item.context["jobs"][0]["log_kept"] is False
        assert ledger.github_error == "GitHub rate limit reached"
    finally:
        await ledger.stop()
        await store.close()


@pytest.mark.parametrize("budget", [120, 160, 400])
def test_log_pages_fit_even_a_tiny_budget_and_read_back_whole(budget: int) -> None:
    text = "€" * 2500 + "\nshort\n" + "y" * 300
    log = {"job": 1, "run": "1/1", "truncated": False, "bytes": len(text), "text": text}
    pages = [render_job_log(log, 0, budget)]
    while "next_offset" in pages[-1]:
        pages.append(render_job_log(log, pages[-1]["next_offset"], budget))
    for page in pages:
        assert estimate_tokens(json.dumps(ok(page), ensure_ascii=False, indent=2)) <= budget
    joined = "".join(segment for page in pages for segment in page["lines"])
    assert joined == "€" * 2500 + "short" + "y" * 300


async def test_an_acknowledged_report_is_not_reopened_by_later_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        down = httpx.MockTransport(lambda _request: httpx.Response(500))
        async with httpx.AsyncClient(transport=down) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        assert item.context["jobs"][0]["log_kept"] is False
        await ledger.execute("orchestrator", "ack", "ack-main-red", {"item": item.id})
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [])) as client:
            await poller(ledger, monkeypatch).poll(client)
        _, visible = await ledger.read_next("orchestrator", 0, 50)
        open_items = [row for row in visible if row.kind == MAIN_RED and row.state == "open"]
        assert open_items == []
    finally:
        await ledger.stop()
        await store.close()


def actions_log(
    steps: list[tuple[str, list[str]]], *, error_at: str, cleanup: bool = True, second: int = 0
) -> str:
    """A raw job log: timestamped lines, step groups, the ##[error] mark, then the cleanup."""
    out: list[str] = []
    for name, output in steps:
        out += [
            f"##[group]Run {name}",
            name,
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            *output,
        ]
    out.append(f"##[error]{error_at}")
    if cleanup:
        out += [
            "Post job cleanup.",
            "[command]/usr/bin/git submodule foreach --recursive git config --local --name-only",
            "Cleaning up orphan processes",
            "##[warning]Node.js 20 actions are deprecated.",
        ]
    return "\n".join(f"2026-11-30T11:00:{second:02d}.1234567Z {line}" for line in out)


PYTEST_FAILURE = actions_log(
    [
        ("actions/checkout@v4", ["Syncing repository", "error: none of these is a failure"]),
        (
            "uv run pytest -q",
            [
                "collected 40 items",
                "_____ test_y _____",
                "E   assert 1 == 2",
                "FAILED tests/test_x.py::test_y - assert 1 == 2",
                "FAILED tests/test_x.py::test_z",
                "2 failed, 38 passed in 3.2s",
            ],
        ),
    ],
    error_at="Process completed with exit code 1.",
)


def test_the_failure_is_the_failing_step_not_the_cleanup_after_it() -> None:
    failure = locate_failure(PYTEST_FAILURE)
    assert failure is not None
    assert failure.step == "Run uv run pytest -q"
    lines = log_lines(PYTEST_FAILURE)
    assert lines[failure.line] == "E   assert 1 == 2"
    assert lines[failure.step_line or 0] == "##[group]Run uv run pytest -q"
    assert failure.tests == ("tests/test_x.py::test_y", "tests/test_x.py::test_z")
    assert log_excerpt(PYTEST_FAILURE) == (
        "E   assert 1 == 2\nFAILED tests/test_x.py::test_y - assert 1 == 2\n"
        "FAILED tests/test_x.py::test_z"
    )


def test_a_failure_with_no_error_text_shows_the_steps_own_output_before_the_error_mark() -> None:
    log = actions_log(
        [("make build", ["compiling", "linking"])], error_at="Process completed with exit code 2."
    )
    failure = locate_failure(log)
    assert failure is not None
    assert failure.step == "Run make build"
    assert log_lines(log)[failure.line] == "compiling"
    assert log_excerpt(log).splitlines() == ["compiling", "linking"]


def test_an_error_mark_that_says_more_than_the_exit_status_is_the_failure() -> None:
    log = actions_log([("node build.js", ["compiling"])], error_at="Cannot find module 'left-pad'")
    failure = locate_failure(log)
    assert failure is not None
    assert log_lines(log)[failure.line] == "##[error]Cannot find module 'left-pad'"


def test_a_log_without_markers_has_no_failure_and_skips_the_cleanup_in_its_excerpt() -> None:
    text = "setup\nrunning\nall quiet\nPost job cleanup.\n[command]git config\nCleaning up"
    assert locate_failure(text) is None
    assert log_excerpt(text) == "setup\nrunning\nall quiet"
    assert locate_failure("") is None
    assert log_excerpt("") == ""


def test_a_log_cut_before_its_step_marker_still_finds_the_failure() -> None:
    cut = "\n".join(PYTEST_FAILURE.splitlines()[-14:])
    failure = locate_failure(cut)
    assert failure is not None
    assert failure.step is None
    assert log_excerpt(cut).splitlines()[0].startswith("E ")


async def test_every_failing_job_names_its_step_and_the_excerpt_starts_at_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(ledger, run_record("failure"))
        async with httpx.AsyncClient(
            transport=serve_logs(monkeypatch, [], {7: PYTEST_FAILURE})
        ) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        [job] = item.context["jobs"]
        assert job["failing_step"] == "Run uv run pytest -q"
        assert job["log_excerpt"].startswith("E   assert 1 == 2\n")
        assert "Post job cleanup" not in job["log_excerpt"]
        assert job["failing_tests"] == ["tests/test_x.py::test_y", "tests/test_x.py::test_z"]
        assert "root_cause" not in item.context  # one failing job is not a comparison
    finally:
        await ledger.stop()
        await store.close()


@pytest.mark.parametrize(
    "step_data",
    [
        pytest.param({}, id="no-steps"),
        pytest.param(
            {"steps": [{"number": 1, "name": "Checkout", "conclusion": "success"}]},
            id="no-failed-step",
        ),
        pytest.param(
            {"steps": [{"number": 1, "name": " ", "conclusion": "failure"}]},
            id="blank-failed-step-name",
        ),
    ],
)
async def test_red_main_names_the_api_step_and_keeps_log_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step_data: dict[str, Any]
) -> None:
    ledger, store = await build(tmp_path)
    run = {
        "id": 100,
        "name": "CI",
        "status": "completed",
        "conclusion": "failure",
        "head_sha": HEAD,
        "run_attempt": 1,
        "workflow_id": 5,
        "created_at": NOW,
        "event": "push",
        "head_branch": "main",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
    }
    name = "Run the unit test suite"
    failed = {"status": "completed", "conclusion": "failure"}
    jobs = [
        {
            **failed,
            "id": 7,
            "name": "tests",
            "steps": [
                {"number": 1, "name": "Checkout", "conclusion": "success"},
                {"number": 2, "name": name, "conclusion": "failure"},
                {"number": 3, "name": "Collect test artifacts", "conclusion": "failure"},
            ],
        },
        {**failed, "id": 8, "name": "lint", **step_data},
    ]
    runs_path = f"/repos/{REPO}/actions/workflows/ci.yml/runs"
    jobs_path = f"/repos/{REPO}/actions/runs/100/attempts/1/jobs"
    requests: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == runs_path:
            return httpx.Response(200, json={"total_count": 1, "workflow_runs": [run]})
        assert request.url.path == jobs_path
        return httpx.Response(200, json={"total_count": 2, "jobs": jobs})

    try:
        main = GitHubResource((), attributes={"branch": "main", "head_sha": HEAD})
        api = GitHubReadClient(API, REPO)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            resource = await fetch_main_ci(api, client, "fixture", "ci.yml", None, main)
        assert requests == [runs_path, jobs_path]
        await seed(ledger, *resource.records)
        lint_log = actions_log(
            [("uv run ruff check", ["F401 unused import"])], error_at="exit 1", second=9
        )
        transport = serve_logs(monkeypatch, [], {7: PYTEST_FAILURE, 8: lint_log})
        async with httpx.AsyncClient(transport=transport) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        tests, lint = item.context["jobs"]
        failed_tests = ["tests/test_x.py::test_y", "tests/test_x.py::test_z"]
        assert lint["failing_step"] == "Run uv run ruff check"
        assert tests["log_excerpt"].splitlines()[0] == "E   assert 1 == 2"
        assert tests["failing_tests"] == failed_tests
        kept = await ledger.read_job_log("orchestrator", 7)
        page = render_job_log(kept, 0, 2000, at="failure")
        assert page["offset"] == page["failure_offset"] == 12
        assert page["lines"][0].endswith("E   assert 1 == 2")
        assert tests["failing_step"] == name
        assert item.context["root_cause"] == {
            "job": 7,
            "name": "tests",
            "failing_step": name,
            "tests": failed_tests,
        }
    finally:
        await ledger.stop()
        await store.close()


def test_the_api_step_name_is_available_before_the_log() -> None:
    job = {"id": 7, "name": "tests", "conclusion": "failure", "failed_step_name": "Run tests"}
    report = job_report(job, None, None)
    assert report["failing_step"] == "Run tests"
    assert report["log_kept"] is False


def eleven_jobs() -> tuple[list[dict[str, Any]], dict[int, str]]:
    jobs = [
        {
            "id": 100 + n,
            "name": f"job-{n}",
            "status": "completed",
            "conclusion": "failure",
            "check_run_id": 1000 + n,
        }
        for n in range(11)
    ]
    texts: dict[int, str] = {
        100 + n: actions_log(
            [
                (
                    "uv run pytest -q",
                    ["FAILED tests/test_a.py::test_b" if n == 4 else f"boom {n}: " + "x" * 190] * 3,
                )
            ],
            error_at="Process completed with exit code 1.",
            second=10 + n if n != 4 else 1,
        )
        for n in range(11)
    }
    return jobs, texts


async def test_the_item_names_the_job_that_failed_first_and_its_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        jobs, texts = eleven_jobs()
        await seed(ledger, run_record("failure", jobs=jobs))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [], texts)) as client:
            await poller(ledger, monkeypatch).poll(client)
        [item] = await items(ledger)
        assert item.context["jobs_omitted"] == 1
        assert item.context["root_cause"] == {
            "job": 104,
            "name": "job-4",
            "failing_step": "Run uv run pytest -q",
            "tests": ["tests/test_a.py::test_b"],
        }
        assert all(job["failing_step"] == "Run uv run pytest -q" for job in item.context["jobs"])
    finally:
        await ledger.stop()
        await store.close()


def test_no_root_cause_is_named_when_the_first_failures_tie() -> None:
    jobs = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    same = actions_log([("go", ["x"])], error_at="Process completed with exit code 1.")
    logs = {1: {"text": same}, 2: {"text": same}}
    reports = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    assert root_cause(jobs, logs, reports) is None
    assert root_cause(jobs[:1], logs, reports[:1]) is None


def log_with_failure_at(line_count: int, at: int) -> dict[str, Any]:
    text = "\n".join(
        ["##[group]Run pytest", "pytest", "##[endgroup]"]
        + [f"ok {n}" if n != at else "E   boom" for n in range(1, line_count)]
        + ["##[error]Process completed with exit code 1.", "Post job cleanup."]
    )
    return {"job": 1, "run": "1/1", "truncated": False, "bytes": len(text), "text": text}


def test_ci_log_opens_the_page_with_the_first_error_line_of_a_long_log() -> None:
    log = log_with_failure_at(1200, 900)
    start = render_job_log(log, 0, 2000)
    assert "E   boom" not in start["lines"]
    assert start["failure_offset"] == 3 + 899
    assert start["step_offset"] == 0
    page = render_job_log(log, 0, 2000, at="failure")
    assert page["lines"][0] == "E   boom"
    assert page["offset"] == start["failure_offset"]
    step = render_job_log(log, 0, 2000, at="step")
    assert step["lines"][0] == "##[group]Run pytest"
    # Paging on from the failure reads the rest of the log.
    rest = [*page["lines"]]
    while "next_offset" in page:
        page = render_job_log(log, page["next_offset"], 2000)
        rest += page["lines"]
    assert rest[-2:] == ["##[error]Process completed with exit code 1.", "Post job cleanup."]


def test_ci_log_without_a_failure_starts_at_the_offset_whatever_at_says() -> None:
    log = {"job": 1, "run": "1/1", "truncated": False, "bytes": 9, "text": "a\nb\nc"}
    page = render_job_log(log, 1, 2000, at="failure")
    assert page["lines"] == ["b", "c"]
    assert "failure_offset" not in page


@pytest.mark.parametrize("budget", [160, 400])
def test_log_pages_with_failure_marks_still_fit_a_small_budget(budget: int) -> None:
    log = log_with_failure_at(30, 12)
    pages = [render_job_log(log, 0, budget, at="failure")]
    while "next_offset" in pages[-1]:
        pages.append(render_job_log(log, pages[-1]["next_offset"], budget))
    for page in pages:
        assert estimate_tokens(json.dumps(ok(page), ensure_ascii=False, indent=2)) <= budget
    assert pages[0]["lines"][0] == "E   boom"


async def test_long_api_step_names_keep_job_details_in_the_default_page_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        jobs, texts = eleven_jobs()
        name = "Run integration tests and collect diagnostics " * 15 + "for the report"
        for job in jobs:
            job["failed_step_name"] = name
        await seed(ledger, run_record("failure", jobs=jobs))
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, [], texts)) as client:
            await poller(ledger, monkeypatch).poll(client)
        rows = await items(ledger)
        shortened = name[:59] + "…"
        for page in (render_next(0, rows, 0, 2000), render_snapshot("fixture", 0, rows, {}, 2000)):
            [rendered] = page["items"]
            assert "details_omitted" not in rendered
            assert rendered["context"]["root_cause"]["job"] == 104
            assert rendered["context"]["root_cause"]["failing_step"] == shortened
            assert len(rendered["context"]["jobs"]) == 10
            assert all(job["failing_step"] == shortened for job in rendered["context"]["jobs"])
            assert rendered["context"]["jobs"][0]["log_excerpt"].startswith("boom 0:")
            assert estimate_tokens(json.dumps(ok(page), ensure_ascii=False, indent=2)) <= 2000
        [full] = render_next(0, rows, 0, 5000)["items"]
        assert full["context"]["root_cause"]["failing_step"] == name
        assert all(job["failing_step"] == name for job in full["context"]["jobs"])
    finally:
        await ledger.stop()
        await store.close()


def test_the_excerpt_stops_at_the_cleanup_even_when_the_error_is_the_last_line() -> None:
    log = actions_log(
        [("tool check", ["checking", "Found 3 errors."])],
        error_at="Process completed with exit code 1.",
    )
    assert log_excerpt(log) == "Found 3 errors."
    bare = actions_log([("make", [])], error_at="Process completed with exit code 2.")
    assert log_excerpt(bare) == "##[error]Process completed with exit code 2."
    assert log_excerpt("Post job cleanup.\n[command]git config") == ""


def test_the_failing_step_is_the_last_one_that_errors_not_an_earlier_annotation() -> None:
    text = "\n".join(
        [
            "##[group]Run lint",
            "##[endgroup]",
            "##[error]lint.py:3 allowed to fail",
            "##[group]Run uv run pytest",
            "##[endgroup]",
            "E   assert False",
            "##[error]Process completed with exit code 1.",
            "Post job cleanup.",
        ]
    )
    failure = locate_failure(text)
    assert failure is not None
    assert failure.step == "Run uv run pytest"
    assert log_lines(text)[failure.line] == "E   assert False"


def test_ansi_colors_do_not_hide_the_failure_or_reach_the_excerpt() -> None:
    red = "\x1b[31m"
    text = "\n".join(
        [
            "2026-11-30T11:00:00.1Z ##[group]Run uv run pytest",
            "2026-11-30T11:00:00.1Z ##[endgroup]",
            f"2026-11-30T11:00:00.2Z {red}FAILED\x1b[0m tests/test_x.py::test_y - boom",
            f"2026-11-30T11:00:00.3Z {red}FAILED tests/test_x.py::test_z\x1b[0m",
            "2026-11-30T11:00:00.4Z ##[error]Process completed with exit code 1.",
        ]
    )
    failure = locate_failure(text)
    assert failure is not None
    assert failure.tests == ("tests/test_x.py::test_y", "tests/test_x.py::test_z")
    assert "\x1b" not in log_excerpt(text)


def test_a_stray_error_line_without_a_failure_mark_cannot_rank_a_job() -> None:
    stamp = "2026-11-30T11:00:01.1Z "
    text = f"{stamp}##[group]Run go\n{stamp}##[endgroup]\n{stamp}warning: error recovered\n"
    failure = locate_failure(text)
    assert failure is not None
    assert failure.at is None  # found for the excerpt, but it proves no time
    jobs = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    marked = actions_log([("go", ["x"])], error_at="Process completed with exit code 1.")
    reports = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    assert root_cause(jobs, {1: {"text": text}, 2: {"text": marked}}, reports) is None


def test_only_the_first_twenty_failed_tests_are_collected() -> None:
    summary = [f"FAILED tests/test_x.py::test_{n}" for n in range(500)]
    text = "\n".join(["##[group]Run pytest", "##[endgroup]", *summary, "##[error]exit 1"])
    failure = locate_failure(text)
    assert failure is not None
    assert failure.tests == tuple(f"tests/test_x.py::test_{n}" for n in range(20))


def test_no_root_cause_is_named_while_a_listed_job_has_no_located_failure() -> None:
    jobs = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}, {"id": 3, "name": "c"}]
    early = actions_log([("go", ["x"])], error_at="Process completed with exit code 1.", second=1)
    late = actions_log([("go", ["x"])], error_at="Process completed with exit code 1.", second=9)
    reports = [{"id": job["id"], "name": job["name"]} for job in jobs]
    logs = {1: {"text": late}, 2: {"text": early}}  # job 3's log is not kept yet
    assert root_cause(jobs, logs, reports) is None
    assert root_cause(jobs[:2], logs, reports[:2]) == {
        "job": 2,
        "name": "b",
        "failing_step": "Run go",
    }


def test_a_parametrized_test_id_with_spaces_is_kept_whole() -> None:
    text = "\n".join(
        [
            "##[group]Run pytest",
            "##[endgroup]",
            "FAILED tests/test_api.py::test_value[hello world] - AssertionError: mismatch",
            "FAILED tests/test_api.py::test_value[a - b]",
            "FAILED tests/test_api.py::test_plain",
            "##[error]Process completed with exit code 1.",
        ]
    )
    failure = locate_failure(text)
    assert failure is not None
    assert failure.tests == (
        "tests/test_api.py::test_value[hello world]",
        "tests/test_api.py::test_value[a - b]",
        "tests/test_api.py::test_plain",
    )


def test_a_failure_in_a_post_step_after_the_cleanup_line_is_found() -> None:
    text = "\n".join(
        [
            "##[group]Run uv run pytest",
            "##[endgroup]",
            "all passed",
            "Post job cleanup.",
            "##[group]Post Run actions/cache@v4",
            "##[endgroup]",
            "Cache save failed: disk full",
            "##[error]Failed to save cache",
        ]
    )
    failure = locate_failure(text)
    assert failure is not None
    assert failure.step == "Post Run actions/cache@v4"
    assert log_lines(text)[failure.line] == "Cache save failed: disk full"
    assert log_excerpt(text).splitlines() == [
        "Cache save failed: disk full",
        "##[error]Failed to save cache",
    ]
    # An error before the cleanup still wins over noise after it.
    earlier = text.replace(
        "all passed", "E   assert False\n##[error]Process completed with exit code 1."
    )
    kept = locate_failure(earlier)
    assert kept is not None
    assert kept.step == "Run uv run pytest"
