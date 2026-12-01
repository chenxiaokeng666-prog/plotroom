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
from plotroom.adapters.github.details import MAX_LOG_ATTEMPTS, GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.envelope import ok
from plotroom.core.events import LedgerError, NewEvent
from plotroom.core.github_projection import CHECKS, MAIN_CI, GitHubRecord, GitHubResource
from plotroom.core.ledger import Ledger
from plotroom.core.main_red import MAIN_RED, MAIN_RED_REPORTED, MAX_LOG_CHARS
from plotroom.core.merge_flakes import MAIN_FLAKE_EVENT
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.snapshot import estimate_tokens, render_job_log
from plotroom.core.unit_of_work import UnitOfWork

REPO = "fixture/repo"
API = "https://api.github.com"
NOW = "2026-11-30T12:00:00.000000Z"
HEAD = "a" * 40
LOG_HOST = "https://results-receiver.actions.githubusercontent.com"


def run_record(
    conclusion: str, *, run: int = 100, jobs: list[dict[str, Any]] | None = None
) -> GitHubRecord:
    fields = {
        "id": run,
        "status": "completed",
        "conclusion": conclusion,
        "head_sha": HEAD,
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


def serve_logs(monkeypatch: pytest.MonkeyPatch, seen: list[int]) -> httpx.MockTransport:
    async def tail(url: httpx.URL, keep: int, limit: int) -> tuple[bytes, int]:
        assert url.host == "results-receiver.actions.githubusercontent.com"
        body = LOG.encode()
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


async def items(ledger: Ledger) -> list[Any]:
    _, rows = await ledger.read_next("orchestrator", 0, 50)
    return [row for row in rows if row.kind == MAIN_RED]


async def test_red_run_opens_one_item_with_tests_excerpts_and_readable_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        tests = [
            {"path": "tests/test_x.py", "test_id": "test_y", "excerpt": "l1\nl2\nl3\nl4\nl5"},
            {"path": "tests/test_x.py", "test_id": "test_z", "excerpt": "only one"},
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
                {"path": "tests/test_x.py", "test": "test_y", "excerpt": "l1\nl2\nl3"},
                {"path": "tests/test_x.py", "test": "test_z", "excerpt": "only one"},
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


async def test_a_job_without_test_evidence_gets_the_log_tail_as_its_excerpt(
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
        assert job["log_excerpt"] == "line 300\nFAILED tests/test_x.py::test_y\nassert 1 == 2"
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


async def test_green_clears_the_item_and_flakes_and_canceled_runs_do_not_report(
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

            await seed(ledger, run_record("cancelled", run=102), run_record("success", run=101))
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
