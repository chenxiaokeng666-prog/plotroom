"""A worker reads the CI state and the failing-job logs of the pull requests it owns, and no more."""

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
from plotroom.core.claims import Claim
from plotroom.core.events import LedgerError
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import (
    CHECKS,
    FILES,
    MAIN_CI,
    GitHubRecord,
    GitHubResource,
)
from plotroom.core.lanes import Lane
from plotroom.core.ledger import Ledger
from plotroom.core.main_red import JOB_LOGS, MAX_LOG_CHARS
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.snapshot import render_job_log
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.core.worker_ci import PULL_HEAD_SHA

REPO = "fixture/repo"
API = "https://api.github.com"
NOW = "2026-12-03T12:00:00.000000Z"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
LOG_HOST = "https://results-receiver.actions.githubusercontent.com"
LOG = "\n".join(f"line {n}" for n in range(1, 40)) + "\nFAILED tests/test_x.py::test_y\nboom"


def pull(
    number: int, branch: str, head: str = HEAD, *, head_repository: str | None = REPO
) -> PullRequest:
    return PullRequest(
        REPO, number, branch, head, head_repository, "open", NOW, NOW, True, 1, title="t"
    )


def check(
    check_id: int,
    name: str,
    conclusion: str | None,
    *,
    head: str = HEAD,
    run: int = 500,
    url: bool = True,
    job: int | None = None,
    pulls: list[int] | None = None,
) -> GitHubRecord:
    details: dict[str, Any] = {"pull_numbers": [5, 6, 8] if pulls is None else pulls}
    if url:
        details["run_url"] = f"https://github.com/{REPO}/actions/runs/{run}/job/{job or check_id}"
    return GitHubRecord(
        str(check_id),
        "check_run",
        {
            "id": check_id,
            "name": name,
            "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion,
            "head_sha": head,
        },
        details=details,
    )


def files(number: int, head: str, *paths: str) -> GitHubResource:
    return GitHubResource(
        tuple(
            GitHubRecord(
                path,
                "pull_file",
                {"number": number, "head_sha": head, "path": path, "status": "modified"},
            )
            for path in paths
        ),
        attributes={"head_sha": head, "pull_version": 1, "pull_updated_at": NOW},
    )


async def build(tmp_path: Path, policy: GatePolicy | None = None) -> tuple[Ledger, SqliteStore]:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        FixedClock(datetime.fromisoformat(NOW)),
        github_repository=REPO,
        merge_gate_policy=policy or GatePolicy(ignore_checks=("Merge gate",)),
    )
    ledger.start()
    await ledger.set_github_error(None)
    return ledger, store


async def seed(
    ledger: Ledger,
    *,
    lanes: tuple[Lane, ...] = (),
    claims: tuple[Claim, ...] = (),
    pulls: tuple[PullRequest, ...] = (),
    checks: dict[str, tuple[GitHubRecord, ...]] | None = None,
    changed: dict[int, tuple[str, ...]] | None = None,
) -> None:
    async def write(uow: UnitOfWork) -> None:
        for lane in lanes:
            await uow.save_lane(lane)
        if claims:
            await uow.save_claims(list(claims))
        for one in pulls:
            await uow.save_pull_request(one)
            if changed is not None and one.number in changed:
                await uow.save_github_resource(
                    REPO,
                    FILES,
                    str(one.number),
                    files(one.number, one.head_sha, *changed[one.number]),
                )
        for head, records in (checks or {}).items():
            await uow.save_github_resource(REPO, CHECKS, head, GitHubResource(records, as_of=NOW))

    await ledger.run("system", write)


def lane(lane_id: str, worker: str, branch: str, **fields: Any) -> Lane:
    return Lane(lane_id, worker, (), branch, **fields)


CHECKS_AT_HEAD = (
    check(11, "check python 3.14", "success"),
    check(12, "check python 3.15", "failure", run=501),
    check(13, "Merge gate", "failure", run=502),
    check(14, "kody", "failure", url=False),
)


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


def serve_logs(
    monkeypatch: pytest.MonkeyPatch,
    seen: list[int],
    *,
    status: int = 302,
    body: bytes | None = None,
) -> httpx.MockTransport:
    async def feed(url: httpx.URL, limit: int, on_chunk: Any) -> int:
        data = body if body is not None else LOG.encode()
        for start in range(0, len(data), 8192):
            on_chunk(data[start : start + 8192])
        return len(data)

    monkeypatch.setattr(job_logs_module, "download_chunks", feed)

    def handle(request: httpx.Request) -> httpx.Response:
        prefix = f"/repos/{REPO}/actions/jobs/"
        assert request.url.path.startswith(prefix)
        job = int(request.url.path.removeprefix(prefix).removesuffix("/logs"))
        seen.append(job)
        if status != 302:
            return httpx.Response(status)
        return httpx.Response(302, headers={"Location": f"{LOG_HOST}/logs/{job}"})

    return httpx.MockTransport(handle)


async def refused(call: Any) -> str:
    with pytest.raises(LedgerError) as denied:
        await call
    return denied.value.code


async def test_a_worker_reads_the_checks_of_a_pull_request_on_its_lane_branch(
    tmp_path: Path,
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        ci = (await ledger.read_pull_ci("worker:w", 5)).render()
        assert (ci["pr"], ci["head_sha"], ci["complete"]) == (5, HEAD, True)
        assert ci["checks"] == [
            {"name": "Merge gate", "status": "completed", "conclusion": "failure", "ignored": True},
            {"name": "check python 3.14", "status": "completed", "conclusion": "success"},
            {
                "name": "check python 3.15",
                "status": "completed",
                "conclusion": "failure",
                "job": 12,
                "log_kept": False,
            },
            {"name": "kody", "status": "completed", "conclusion": "failure"},
        ]
        # The clerk and orchestrator read the same PR, and any other.
        assert (await ledger.read_pull_ci("clerk", 5)).render() == ci
        assert (await ledger.read_pull_ci("orchestrator", 5)).render() == ci
    finally:
        await ledger.stop()
        await store.close()


async def test_a_worker_owns_a_pull_request_on_a_branch_no_lane_has_by_its_claim(
    tmp_path: Path,
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            claims=(Claim("l1", "src/api/**", "the api"),),
            pulls=(pull(6, "codex/other-name"), pull(7, "codex/elsewhere")),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={6: ("README.md", "src/api/routes.py"), 7: ("docs/x.md",)},
        )
        assert (await ledger.read_pull_ci("worker:w", 6)).number == 6
        assert await refused(ledger.read_pull_ci("worker:w", 7)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_claim_does_not_open_another_lanes_pull_request_or_a_fork(
    tmp_path: Path,
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"), lane("l2", "v", "feature/v")),
            claims=(Claim("l1", "src/**", "all of it"),),
            pulls=(
                pull(8, "feature/v"),
                pull(9, "fork-branch", head_repository="someone/fork"),
                pull(10, "feature/w"),
            ),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={8: ("src/a.py",), 9: ("src/a.py",), 10: ("src/a.py",)},
        )
        # Lane l2's branch makes PR 8 l2's; w's claim on src/** does not make it w's.
        assert await refused(ledger.read_pull_ci("worker:w", 8)) == "forbidden"
        assert (await ledger.read_pull_ci("worker:v", 8)).number == 8
        # A pull request from a fork is nobody's by claim.
        assert await refused(ledger.read_pull_ci("worker:w", 9)) == "forbidden"
        assert (await ledger.read_pull_ci("worker:w", 10)).number == 10
    finally:
        await ledger.stop()
        await store.close()


async def test_the_refusals_are_the_same_whether_the_pull_request_exists_or_not(
    tmp_path: Path,
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(
                lane("l1", "w", "feature/w"),
                lane("old", "gone", "feature/gone", state="archived"),
            ),
            pulls=(pull(5, "feature/w"), pull(6, "feature/gone")),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        with pytest.raises(LedgerError) as unowned:
            await ledger.read_pull_ci("worker:w", 6)
        with pytest.raises(LedgerError) as missing:
            await ledger.read_pull_ci("worker:w", 99)
        assert (unowned.value.code, unowned.value.message) == (
            missing.value.code,
            missing.value.message,
        )
        assert unowned.value.code == "forbidden"
        # A worker with no lane, or whose lane is archived, owns nothing.
        assert await refused(ledger.read_pull_ci("worker:nobody", 5)) == "forbidden"
        assert await refused(ledger.read_pull_ci("worker:gone", 6)) == "forbidden"
        # The clerk and orchestrator still tell a missing PR; other roles read nothing.
        assert await refused(ledger.read_pull_ci("clerk", 99)) == "not_found"
        assert await refused(ledger.read_pull_ci("bridge", 5)) == "forbidden"
        assert await refused(ledger.read_pull_ci("drain", 5)) == "forbidden"
        assert await refused(ledger.read_pull_ci("worker:w", 0)) == "invalid"
    finally:
        await ledger.stop()
        await store.close()


async def test_prs_and_the_merge_gate_stay_closed_to_every_worker(tmp_path: Path) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        assert await refused(ledger.read_pulls("worker:w", None, 0, 10)) == "forbidden"
        assert await refused(ledger.merge_gate("worker:w", 5)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


@pytest.mark.parametrize("conclusion", ["failure", "timed_out"])
async def test_the_poller_keeps_the_failing_job_of_an_owned_pull_request_and_the_worker_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conclusion: str
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"), lane("l2", "v", "feature/v")),
            pulls=(pull(5, "feature/w"),),
            checks={
                HEAD: (
                    CHECKS_AT_HEAD[0],
                    check(12, "check python 3.15", conclusion, run=501),
                    *CHECKS_AT_HEAD[2:],
                )
            },
        )
        seen: list[int] = []
        assert await refused(ledger.read_job_log("worker:w", 12)) == "not_found"
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
            await poller(ledger, monkeypatch).poll(client)
        # Only the failed, required Actions job is read, and once: not the passing job, the
        # gate's ignored check, or a check with no Actions job.
        assert seen == [12]
        log = await ledger.read_job_log("worker:w", 12)
        assert log["text"] == LOG
        assert log[PULL_HEAD_SHA] == HEAD
        assert (log["run"], log["truncated"], log["bytes"]) == ("501", False, len(LOG))
        page = render_job_log(log, 0, 4000, at="failure")
        assert page["failure_offset"] == 39
        assert (await ledger.read_pull_ci("worker:w", 5)).render()["checks"][2]["log_kept"] is True
        # The clerk and orchestrator read the same log.
        assert (await ledger.read_job_log("clerk", 12))["text"] == LOG
        # Another worker, with its own lane, may not.
        assert await refused(ledger.read_job_log("worker:v", 12)) == "forbidden"
        assert await refused(ledger.read_job_log("worker:nobody", 12)) == "forbidden"
        # A job that is not a failed job of an owned PR is refused, kept or not.
        assert await refused(ledger.read_job_log("worker:w", 11)) == "forbidden"
        assert await refused(ledger.read_job_log("worker:w", 99)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_red_main_job_log_is_never_a_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w", HEAD),),
            checks={HEAD: CHECKS_AT_HEAD},
        )

        async def keep(uow: UnitOfWork) -> None:
            # The job of a red main run kept earlier, sitting at the same id as a PR's failed job.
            await uow.save_github_resource(
                REPO,
                JOB_LOGS,
                "12",
                GitHubResource((), attributes={"job": 12, "text": "main", "run": "9/1"}),
            )
            await uow.save_github_resource(
                REPO,
                JOB_LOGS,
                "77",
                GitHubResource((), attributes={"job": 77, "text": "main", "run": "9/1"}),
            )

        await ledger.run("system", keep)
        assert await refused(ledger.read_job_log("worker:w", 12)) == "forbidden"
        assert await refused(ledger.read_job_log("worker:w", 77)) == "forbidden"
        assert (await ledger.read_job_log("orchestrator", 77))["text"] == "main"
    finally:
        await ledger.stop()
        await store.close()


async def test_no_request_is_spent_on_a_pull_request_no_worker_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            claims=(Claim("l1", "src/api/**", "the api"),),
            pulls=(
                pull(5, "feature/nobody"),
                pull(6, "feature/fork", head_repository="someone/fork"),
                pull(7, "feature/claimless"),
            ),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={5: ("docs/a.md",), 6: ("src/api/x.py",), 7: ("src/api/y.py",)},
        )
        # PR 7's list was read for another head, so it confirms nothing about the current one.
        await ledger.run(
            "system",
            lambda uow: uow.save_github_resource(
                REPO, FILES, "7", files(7, OTHER_HEAD, "src/api/y.py")
            ),
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == []
    finally:
        await ledger.stop()
        await store.close()


async def test_a_pull_request_owned_by_claim_has_its_log_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            claims=(Claim("l1", "src/api/**", "the api"),),
            pulls=(pull(6, "codex/other"),),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={6: ("src/api/x.py",)},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == [12]
        assert (await ledger.read_job_log("worker:w", 12))["text"] == LOG
    finally:
        await ledger.stop()
        await store.close()


async def test_a_long_log_is_kept_within_the_limit_with_markers_and_the_failure_offset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = ["##[group]Run npx playwright test", "##[endgroup]"]
    lines += [f"progress {n} " + "x" * 80 for n in range(8)]
    lines += ["  1) [chromium] > a.spec.ts:3:1 > first", "Error: expected 1, got 2"]
    lines += [f"filler {n} " + "y" * 80 for n in range(8000)]
    lines += ["##[error]Process completed with exit code 1.", "Post job cleanup."]
    body = ("\n".join(lines) + "\n").encode()
    assert len(body) > 2 * MAX_LOG_CHARS
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen, body=body)) as client:
            await poller(ledger, monkeypatch).poll(client)
        log = await ledger.read_job_log("worker:w", 12)
        assert seen == [12]
        assert log["truncated"] is True
        assert log["bytes"] == len(body)
        assert len(log["text"].encode()) <= MAX_LOG_CHARS + 200
        assert "##[plotroom]lines " in log["text"]
        assert "are not kept" in log["text"]
        page = render_job_log(log, 0, 6000, at="failure")
        assert "Error: expected 1, got 2" in "\n".join(page["lines"][:3])
    finally:
        await ledger.stop()
        await store.close()


async def test_a_failing_download_is_tried_a_bounded_number_of_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        seen: list[int] = []
        one = poller(ledger, monkeypatch)
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen, status=404)) as client:
            for _ in range(MAX_LOG_ATTEMPTS + 3):
                await one.poll(client)
        assert seen == [12] * MAX_LOG_ATTEMPTS
        assert await refused(ledger.read_job_log("worker:w", 12)) == "not_found"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_new_head_keeps_the_new_heads_failing_job_and_the_old_log_stops_being_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
            await seed(
                ledger,
                pulls=(pull(5, "feature/w", OTHER_HEAD),),
                checks={OTHER_HEAD: (check(21, "check python 3.14", "failure", head=OTHER_HEAD),)},
            )
            await poller(ledger, monkeypatch).poll(client)
        assert seen == [12, 21]
        assert (await ledger.read_job_log("worker:w", 21))["job"] == 21
        assert await refused(ledger.read_job_log("worker:w", 12)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_claim_gives_ownership_to_each_claiming_worker_and_two_lanes_on_a_branch_to_none(
    tmp_path: Path,
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(
                lane("l1", "w", "feature/w"),
                lane("l2", "v", "feature/v"),
                lane("l3", "x", "shared"),
                lane("l4", "y", "shared"),
            ),
            claims=(
                Claim("l1", "src/**", "w"),
                Claim("l2", "src/api/**", "v"),
                Claim("l3", "src/**", "x"),
            ),
            pulls=(pull(5, "codex/free"), pull(6, "shared")),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={5: ("src/api/a.py",), 6: ("src/api/a.py",)},
        )
        for worker in ("w", "v"):
            assert (await ledger.read_pull_ci(f"worker:{worker}", 5)).number == 5
        assert await refused(ledger.read_pull_ci("worker:y", 5)) == "forbidden"
        # Two lanes match the branch of PR 6: it is nobody's, by claim or by branch.
        for worker in ("w", "v", "x", "y"):
            assert await refused(ledger.read_pull_ci(f"worker:{worker}", 6)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_job_of_a_run_on_main_is_not_a_pull_requests_even_at_main_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        # The PR's head is a commit main's CI ran on, so main's failed job is among its checks.
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        await ledger.run(
            "system",
            lambda uow: uow.save_github_resource(
                REPO,
                MAIN_CI,
                "",
                GitHubResource(
                    (GitHubRecord("501/1", "workflow_run", {"id": 501, "head_sha": HEAD}),),
                    attributes={"branch": "main", "head_sha": HEAD, "workflow": "ci.yml"},
                    as_of=NOW,
                ),
            ),
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == []
        assert [
            row.get("job") for row in (await ledger.read_pull_ci("worker:w", 5)).render()["checks"]
        ] == [None] * 4
        assert await refused(ledger.read_job_log("worker:w", 12)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_an_ignored_check_has_no_job_to_read_and_at_most_ten_jobs_are_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = tuple(check(100 + n, f"job {n:02d}", "failure", run=600) for n in range(12))
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: (*CHECKS_AT_HEAD, *many)},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == [12, *range(100, 109)]
        rows = (await ledger.read_pull_ci("worker:w", 5)).render()["checks"]
        listed = {row["name"]: row.get("job") for row in rows}
        assert listed["Merge gate"] is None  # ignored: no job, no log
        assert await refused(ledger.read_job_log("worker:w", 13)) == "forbidden"
        # pr_ci and ci_log agree: a job past the limit is neither listed nor readable.
        assert listed["job 11"] is None
        assert await refused(ledger.read_job_log("worker:w", 111)) == "forbidden"
        assert (await ledger.read_job_log("worker:w", 100))["job"] == 100
    finally:
        await ledger.stop()
        await store.close()


async def test_another_lanes_pull_request_that_overlaps_a_claim_is_closed_for_state_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"), lane("l2", "v", "feature/v")),
            claims=(Claim("l1", "src/**", "all of it"),),
            pulls=(pull(8, "feature/v"),),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={8: ("src/a.py",)},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == [12]  # lane v's own PR has its log kept, for v
        assert await refused(ledger.read_pull_ci("worker:w", 8)) == "forbidden"
        assert await refused(ledger.read_job_log("worker:w", 12)) == "forbidden"
        assert (await ledger.read_pull_ci("worker:v", 8)).number == 8
        assert (await ledger.read_job_log("worker:v", 12))["text"] == LOG
    finally:
        await ledger.stop()
        await store.close()


async def test_the_job_id_comes_from_the_page_url_not_from_the_check_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: (check(31, "tests", "failure", job=9031),)},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == [9031]
        [row] = (await ledger.read_pull_ci("worker:w", 5)).render()["checks"]
        assert (row["job"], row["log_kept"]) == (9031, True)
        assert (await ledger.read_job_log("worker:w", 9031))["job"] == 9031
        assert await refused(ledger.read_job_log("worker:w", 31)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_check_that_does_not_name_the_pull_request_gets_no_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        # A check on this head from a push to main names no pull request: not positively the PR's.
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: (check(41, "tests", "failure", pulls=[]),)},
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert seen == []
        [row] = (await ledger.read_pull_ci("worker:w", 5)).render()["checks"]
        assert "job" not in row
        assert await refused(ledger.read_job_log("worker:w", 41)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_file_list_read_before_the_pull_requests_last_change_confers_no_claim(
    tmp_path: Path,
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            claims=(Claim("l1", "src/api/**", "the api"),),
            pulls=(pull(6, "codex/other"),),
            checks={HEAD: CHECKS_AT_HEAD},
            changed={6: ("src/api/x.py",)},
        )
        assert (await ledger.read_pull_ci("worker:w", 6)).number == 6
        # The PR is retargeted: its version moves, the head does not, the list is old.
        moved = PullRequest(
            REPO, 6, "codex/other", HEAD, REPO, "open", "2026-12-03T13:00:00.000000Z", NOW, True, 2
        )
        await ledger.run("system", lambda uow: uow.save_pull_request(moved))
        assert await refused(ledger.read_pull_ci("worker:w", 6)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_two_pull_requests_on_one_head_cost_one_download_and_same_named_jobs_stay_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"), lane("l2", "v", "feature/v")),
            pulls=(pull(5, "feature/w"), pull(6, "feature/v")),
            checks={
                HEAD: (
                    # The same job name in two workflows; the later one passed.
                    check(51, "build", "failure", run=700),
                    check(52, "build", "success", run=701),
                    check(53, "tests", "failure", run=700),
                )
            },
        )
        seen: list[int] = []
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await poller(ledger, monkeypatch).poll(client)
        assert sorted(seen) == [51, 53]
        rows = (await ledger.read_pull_ci("worker:w", 5)).render()["checks"]
        assert [(row["name"], row["conclusion"], row.get("job")) for row in rows] == [
            ("build", "failure", 51),
            ("build", "success", None),
            ("tests", "failure", 53),
        ]
    finally:
        await ledger.stop()
        await store.close()
