"""A merged PR is not left alone while a JUnit read of its head is still open."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import pytest

from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github.details import MAX_JUNIT_WAITS, GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.adapters.store_sqlite.migrate import alembic_config, upgrade_to_head
from plotroom.core.catalog import build_catalog
from plotroom.core.github import JUNIT_WAIT, ObservedPull, apply_pull_poll
from plotroom.core.github_projection import CHECKS, GitHubRecord, GitHubResource, apply_resource
from plotroom.core.ledger import Ledger
from test_github_details import API, FIRST, NOW, REPO
from test_migrations import _migrations_at  # pyright: ignore[reportPrivateUsage]


def head_checks(state: str | None) -> GitHubResource:
    details: dict[str, Any] = {"pull_numbers": []}
    if state:
        details["junit_state"] = state
    fields = {"id": 1, "name": "test", "head_sha": FIRST, "status": "completed"}
    return GitHubResource(
        (GitHubRecord("1", "check_run", {**fields, "conclusion": "failure"}, details=details),)
    )


@pytest.mark.parametrize("state", ["deferred", "retry_deferred", "unavailable", "pending"])
@pytest.mark.parametrize("resolves", [True, False])
async def test_a_merged_pr_stays_polled_until_its_junit_reads_end(
    tmp_path: Path, state: str, resolves: bool
) -> None:
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    ledger.start()
    poller = GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )
    try:
        observed = ObservedPull(4, "worker", FIRST, REPO, "merged", NOW, "")
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, (observed,), NOW))

        async def read(junit: str | None) -> bool:
            await ledger.run(
                "system",
                lambda uow: apply_resource(uow, REPO, CHECKS, FIRST, head_checks(junit), NOW),
            )
            pull = await ledger.pull_request(REPO, 4)
            assert pull is not None
            await poller._record_pull_attempt(pull, True)  # pyright: ignore[reportPrivateUsage]
            return any(target.number == 4 for target in await ledger.github_pull_targets(REPO))

        assert await read(state)
        if resolves:
            assert not await read("no_report")
        else:
            for _ in range(MAX_JUNIT_WAITS - 1):
                assert await read(state)
            assert not await read(state)  # the reads had their turns
    finally:
        await ledger.stop()
        await store.close()


@pytest.mark.parametrize("shared", ["", "open", "merged"])
async def test_a_merged_pr_leaving_with_unread_checks_closes_them_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, shared: str
) -> None:
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    ledger.start()
    poller = GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )
    try:
        pulls = [ObservedPull(4, "worker", FIRST, REPO, "merged", NOW, "")]
        if shared:  # another PR on the same head, open or merged later, goes on reading it
            state: Literal["open", "merged"] = "open" if shared == "open" else "merged"
            pulls.append(ObservedPull(5, "other", FIRST, REPO, state, NOW, ""))
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, tuple(pulls), NOW))
        checks = head_checks("retry_deferred")
        history = {"1": {"fields": checks.records[0].fields, "details": checks.records[0].details}}
        checks = GitHubResource(checks.records, attributes={"prior_failures": history})
        await ledger.run(
            "system", lambda uow: apply_resource(uow, REPO, CHECKS, FIRST, checks, NOW)
        )
        pull = await ledger.pull_request(REPO, 4)
        assert pull is not None
        for _ in range(MAX_JUNIT_WAITS + 1):
            await poller._record_pull_attempt(pull, True)  # pyright: ignore[reportPrivateUsage]
        assert not any(target.number == 4 for target in await ledger.github_pull_targets(REPO))
        stored = await ledger.github_resource(REPO, CHECKS, FIRST)
        assert stored is not None
        details = stored.records[0].details
        prior = stored.attributes["prior_failures"]["1"]["details"]
        said = [r.getMessage() for r in caplog.records if "left the poll" in r.getMessage()]
        assert said == [
            f"Merged PR #4 left the poll after {MAX_JUNIT_WAITS} passes with 1 checks unread on "
            f"head {FIRST}" + ("; another PR on that head goes on reading them" if shared else "")
        ]
        if shared:
            assert details["junit_state"] == prior["junit_state"] == "retry_deferred"
            return
        # A final state that proves nothing, with a cause that says the check was not read.
        assert details["junit_state"] == prior["junit_state"] == "unreadable"
        assert (
            details["junit_final"]
            == prior["junit_final"]
            == (
                f"not read: the merged PR left the poll after {MAX_JUNIT_WAITS} passes with this "
                "read open"
            )
        )
    finally:
        await ledger.stop()
        await store.close()


async def test_a_final_junit_state_does_not_hold_a_merged_pr(tmp_path: Path) -> None:
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    ledger.start()
    poller = GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )
    try:
        observed = ObservedPull(4, "worker", FIRST, REPO, "merged", NOW, "")
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, (observed,), NOW))
        await ledger.run(
            "system",
            lambda uow: apply_resource(uow, REPO, CHECKS, FIRST, head_checks("unreadable"), NOW),
        )
        pull = await ledger.pull_request(REPO, 4)
        assert pull is not None
        await poller._record_pull_attempt(pull, True)  # pyright: ignore[reportPrivateUsage]
        # No later read can change a final state, so nothing is left to wait for.
        assert not any(target.number == 4 for target in await ledger.github_pull_targets(REPO))
    finally:
        await ledger.stop()
        await store.close()


async def test_the_upgrade_reads_merged_prs_with_an_open_junit_read_again(tmp_path: Path) -> None:
    prior = alembic_config(_migrations_at(tmp_path / "before", "0028"))
    store = SqliteStore("demo", tmp_path)
    try:
        await upgrade_to_head(store._engine, prior)  # pyright: ignore[reportPrivateUsage]
        with closing(sqlite3.connect(store.path)) as db, db:
            resolved = '{"junit_evidence": true, "excerpt": "no \\"junit_state\\" here"}'
            for number, junit in ((1, '{"junit_state": "deferred"}'), (2, resolved)):
                head = str(number) * 40
                db.execute(
                    "INSERT INTO github_pull_requests (repository, number, branch, head_sha, "
                    "head_repository, state, updated_at, as_of, complete, version) "
                    "VALUES (?, ?, 'b', ?, ?, 'merged', ?, ?, 1, 1)",
                    (REPO, number, head, REPO, NOW, NOW),
                )
                db.execute(
                    "INSERT INTO github_resources (repository, resource, scope, records, "
                    "attributes, complete, generation, as_of) "
                    "VALUES (?, 'checks', ?, ?, '{}', 1, 1, ?)",
                    (REPO, head, junit, NOW),
                )
                db.execute(
                    "INSERT INTO github_fetch_cursors (repository, resource, watermark, as_of, "
                    "generation) VALUES (?, ?, 'done', ?, 1)",
                    (REPO, f"pull_details/{number}", NOW),
                )
        await store.migrate()
        with closing(sqlite3.connect(store.path)) as db:
            marks = db.execute(
                "SELECT resource, watermark FROM github_fetch_cursors ORDER BY resource"
            ).fetchall()
        assert marks == [("pull_details/1", f"{JUNIT_WAIT}0"), ("pull_details/2", "done")]
    finally:
        await store.close()


async def test_a_newer_merge_is_read_before_one_held_for_junit(tmp_path: Path) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    try:
        with closing(sqlite3.connect(store.path)) as db, db:
            for number, mark, as_of in (
                (1, f"{JUNIT_WAIT}0", "2026-01-01T00:00:00Z"),
                (2, f"{JUNIT_WAIT}3", "2026-01-01T00:00:00Z"),
                (3, "", "2026-02-01T00:00:00Z"),
            ):
                db.execute(
                    "INSERT INTO github_pull_requests (repository, number, branch, head_sha, "
                    "head_repository, state, updated_at, as_of, complete, version) "
                    "VALUES (?, ?, 'b', ?, ?, 'merged', ?, ?, 1, 1)",
                    (REPO, number, str(number) * 40, REPO, NOW, NOW),
                )
                db.execute(
                    "INSERT INTO github_fetch_cursors (repository, resource, watermark, as_of, "
                    "generation) VALUES (?, ?, ?, ?, 1)",
                    (REPO, f"pull_details/{number}", mark, as_of),
                )
        targets = await store.github_pull_targets(REPO)
        assert [pull.number for pull in targets] == [3, 1]
    finally:
        await store.close()
