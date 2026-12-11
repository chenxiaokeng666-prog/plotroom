"""Lanes, claims, goals and checklists at their edges: patterns, references, retargets, reminders.

Each test fails on main as of 9a98895 for the reason its finding names, and passes once fixed.
"""

import asyncio
import importlib.util
import json
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.adapters.work_items_github_issues import (
    GitHubIssuesWorkItems,
    _bmad_truthy,  # pyright: ignore[reportPrivateUsage]
)
from plotroom.app.runtime import ProjectRuntime
from plotroom.core.catalog import build_catalog
from plotroom.core.claims import PR_CLAIM_OVERLAP
from plotroom.core.events import LedgerError
from plotroom.core.github import PR_OPENED, PULL_REQUESTS, ObservedPull, apply_pull_poll
from plotroom.core.github_projection import (
    FILES,
    ISSUES,
    GitHubRecord,
    GitHubResource,
    apply_resource,
)
from plotroom.core.goal_language import GoalSyntaxError, parse_goal
from plotroom.core.ledger import Ledger
from plotroom.ports.work_items import WorkItem
from test_goal_projection import issue as goal_issue
from test_goal_projection import verified
from test_trigger_actions import ROUTES
from test_work_items_github_issues import READER, STARTER, write_epic
from test_work_items_github_issues import issue as tracker_issue

REPO = "sample/project"
AT = "2026-12-10T10:00:00.000000Z"
LATER = "2026-12-10T10:05:00.000000Z"
HEAD = "a" * 40


@asynccontextmanager
async def open_ledger(
    directory: Path,
    clock: FixedClock,
    workers: frozenset[str] = frozenset(ROUTES),
) -> AsyncGenerator[tuple[Ledger, SqliteStore]]:
    store = SqliteStore("demo", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(workers, github_repository=REPO),
        clock,
        github_repository=REPO,
        drain_enabled=True,
        live_merge_controller=True,
    )
    ledger.start()
    try:
        await ledger.set_github_error(None)
        yield ledger, store
    finally:
        await ledger.stop()
        await store.close()


async def observe(ledger: Ledger, *pulls: ObservedPull) -> None:
    cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, cursor, pulls, AT))


def opened(number: int, branch: str, state: str = "open", updated_at: str = AT) -> ObservedPull:
    return ObservedPull(number, branch, HEAD, REPO, state, updated_at, "")  # pyright: ignore[reportArgumentType]


async def record_files(ledger: Ledger, number: int, *paths: str) -> None:
    """Record a file list as the fetcher does: pinned to the pull's head, version and update."""
    pull = await ledger.pull_request(REPO, number)
    assert pull is not None
    rows = tuple(
        GitHubRecord(
            path,
            "pull_file",
            {"number": number, "head_sha": pull.head_sha, "path": path, "status": "modified"},
        )
        for path in paths
    )
    attributes = {
        "head_sha": pull.head_sha,
        "pull_version": pull.version,
        "pull_updated_at": pull.updated_at,
    }
    resource = GitHubResource(rows, attributes=attributes)
    await ledger.run(
        "system", lambda uow: apply_resource(uow, REPO, FILES, str(number), resource, AT)
    )
    stored = await ledger.github_resource(REPO, FILES, str(number))
    assert stored is not None
    assert stored.attributes == attributes


async def start_lane(ledger: Ledger, lane: str, worker: str, branch: str, **extra: Any) -> None:
    args: dict[str, Any] = {
        "lane": lane,
        "worker": worker,
        "branch": branch,
        "work_items": [],
        **extra,
    }
    await ledger.execute("orchestrator", "lane_start", f"start-{lane}", args)


async def overlap_prs(ledger: Ledger) -> list[int]:
    _, items, *_ = await ledger.read_board("orchestrator")
    return sorted(item.context["prs"][0] for item in items if item.kind == PR_CLAIM_OVERLAP)


# The GitHub Issues mirror offers a blocked BMad ticket as ready.


async def test_the_issues_mirror_does_not_offer_a_ticket_bmad_reports_blocked(
    tmp_path: Path,
) -> None:
    config = tmp_path / "_bmad/custom/ticketing-store-config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[tickets]\nstore = "github"\nrepo = "Owner/Repo"\n', encoding="utf-8")
    initiative = tmp_path / "initiative"
    write_epic(
        initiative, "epic-one", 20, [(1, "story", "backlog", []), (2, "story", "backlog", [])]
    )
    leaf = initiative / "tickets/epic-one/tickets/story-1.md"
    leaf.write_text(
        leaf.read_text(encoding="utf-8").replace(
            "tracker_status: backlog\n", 'tracker_status: backlog\nblocked_at: "2026-12-10"\n'
        ),
        encoding="utf-8",
    )
    (initiative / "tickets/tickets.toml").write_text(
        '[[epic]]\nid = 1\nslug = "epic-one"\n', encoding="utf-8"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-B",
        str(READER),
        "--project-root",
        str(tmp_path),
        "next",
        str(initiative),
        "--synced",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, (stdout, stderr)
    view = json.loads(stdout)
    expected = tuple(WorkItem(row["tracker_id"], row["title"]) for row in view["ready_to_start"])
    # BMad's own board holds ticket 1 back as blocked and offers only ticket 2.
    assert expected == (WorkItem("2", "Ticket 2"),)
    assert [row["tracker_id"] for row in view["blocked"]] == ["1"]

    # The issue body carries the leaf's frontmatter, as published issues do.
    blocked_body = '```yaml\nid: 1\ntype: story\nblocked_at: "2026-12-10"\n```\n'
    rows = (
        {"resource": "milestone", "number": 1, "state": "open"},
        tracker_issue(20, "epic", "in-progress", sub_issues=[1, 2]),
        tracker_issue(1, "story", "backlog", body=blocked_body),
        tracker_issue(2, "story", "backlog"),
    )

    async def read() -> tuple[dict[str, Any], ...]:
        return rows

    source = GitHubIssuesWorkItems(read, STARTER, config, "owner/repo", milestone=1)
    assert await source.ready_items() == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "~",
        "null",
        "Null",
        "NULL",
        "false",
        "0",
        "-0",
        "true",
        "1",
        "2026-12-10",
        '"null"',
        '"~"',
        "''",
        '"0"',
        "no",
    ],
)
def test_blocked_at_is_read_as_bmad_types_it(value: str) -> None:
    spec = importlib.util.spec_from_file_location("bmad_tickets", READER)
    assert spec is not None
    assert spec.loader is not None
    tickets = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tickets)
    loaded = yaml.load(f"blocked_at: {value}\n", Loader=tickets.FrontmatterLoader)
    node = cast(
        "yaml.Node | None",
        yaml.compose(f"blocked_at: {value}\n", Loader=yaml.SafeLoader),  # pyright: ignore[reportUnknownMemberType]
    )
    assert isinstance(node, yaml.MappingNode)
    [(_, scalar)] = node.value
    assert isinstance(scalar, yaml.ScalarNode)
    assert _bmad_truthy(scalar) is bool(loaded["blocked_at"]), value


# A branch-pattern lane can be told its own PR overlaps its claim.


async def pattern_lane_with_two_prs(ledger: Ledger) -> None:
    await start_lane(ledger, "topic", "relay", "topic/initial", branch_pattern="topic/*")
    claim = {"lane": "topic", "globs": ["src/**"], "reason": "fixture"}
    await ledger.execute("worker:relay", "claim", "claim", claim)
    await observe(ledger, opened(1, "topic/new"), opened(2, "other/branch"))
    await record_files(ledger, 1, "src/api.py")
    await record_files(ledger, 2, "src/api.py")


async def test_a_pr_on_a_pattern_lanes_branch_is_attributed_to_that_lane(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await pattern_lane_with_two_prs(ledger)
        opened_lanes = {
            event.fields["number"]: event.lane_id
            for event in await ledger.events_after(0, limit=250)
            if event.kind == PR_OPENED
        }
        assert opened_lanes == {1: "topic", 2: None}


async def test_a_pattern_lanes_own_pr_does_not_overlap_its_claim(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await pattern_lane_with_two_prs(ledger)
        assert 2 in await overlap_prs(ledger)  # the unrelated PR does conflict
        assert await overlap_prs(ledger) == [2]


@pytest.mark.parametrize(
    ("lanes", "owner"),
    [
        (
            [("exact", "relay", "topic/new", None), ("wide", "desktop", "topic/x", "topic/*")],
            "exact",
        ),
        ([("one", "relay", "topic/a", "topic/*"), ("two", "desktop", "topic/b", "topic/n*")], None),
    ],
    ids=["an exact branch wins", "two patterns attribute none"],
)
async def test_a_branch_is_attributed_only_to_one_clear_lane(
    tmp_path: Path, lanes: list[tuple[str, str, str, str | None]], owner: str | None
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        for lane, worker, branch, pattern in lanes:
            extra = {"branch_pattern": pattern} if pattern is not None else {}
            await start_lane(ledger, lane, worker, branch, **extra)
        await observe(ledger, opened(1, "topic/new"))
        [lane_id] = [
            event.lane_id
            for event in await ledger.events_after(0, limit=250)
            if event.kind == PR_OPENED
        ]
        assert lane_id == owner


# A retargeted PR can keep a claim-overlap warning from its old diff.


async def conflicting_pr(ledger: Ledger) -> None:
    await start_lane(ledger, "alice", "relay", "main-work")
    claim = {"lane": "alice", "globs": ["src/**"], "reason": "fixture"}
    await ledger.execute("worker:relay", "claim", "claim", claim)
    await observe(ledger, opened(1, "other-branch"))
    await record_files(ledger, 1, "src/x.py")
    assert await overlap_prs(ledger) == [1]
    # A retarget: same head, a later update, and no file list read for it yet.
    await observe(ledger, opened(1, "other-branch", updated_at=LATER))
    pull = await ledger.pull_request(REPO, 1)
    assert pull is not None
    assert (pull.head_sha, pull.updated_at) == (HEAD, LATER)


async def overlap_contexts(ledger: Ledger) -> dict[int, dict[str, Any]]:
    _, items, *_ = await ledger.read_board("orchestrator")
    return {item.context["prs"][0]: item.context for item in items if item.kind == PR_CLAIM_OVERLAP}


@pytest.mark.parametrize("reconcile", ["same-head update", "unrelated lane"])
async def test_a_retargeted_prs_old_overlap_is_unconfirmed_until_its_files_are_read(
    tmp_path: Path, reconcile: str
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await conflicting_pr(ledger)
        if reconcile == "unrelated lane":
            await start_lane(ledger, "unrelated", "desktop", "unrelated-branch")
        # The old diff's overlap is no longer presented as confirmed...
        [context] = (await overlap_contexts(ledger)).values()
        assert "unconfirmed" in context
        # ...and once the retargeted PR's own file list is read, the board follows it.
        await record_files(ledger, 1, "docs/readme.md")
        assert await overlap_prs(ledger) == []


async def test_a_comment_does_not_close_a_real_overlap(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await conflicting_pr(ledger)  # a comment moves updated_at just as a retarget does
        assert await overlap_prs(ledger) == [1]
        await record_files(ledger, 1, "src/x.py")  # the same files, read again
        assert await overlap_prs(ledger) == [1]
        [context] = (await overlap_contexts(ledger)).values()
        assert "unconfirmed" not in context


async def test_an_acknowledged_overlap_is_not_reopened_by_a_comment(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await start_lane(ledger, "alice", "relay", "main-work")
        claim = {"lane": "alice", "globs": ["src/**"], "reason": "fixture"}
        await ledger.execute("worker:relay", "claim", "claim", claim)
        await observe(ledger, opened(1, "other-branch"))
        await record_files(ledger, 1, "src/x.py")
        _, items, *_ = await ledger.read_board("orchestrator")
        [item] = [item for item in items if item.kind == PR_CLAIM_OVERLAP]
        await ledger.execute("orchestrator", "ack", "ack", {"item": item.id})

        async def states() -> list[str]:
            return [
                active.state
                for active in await ledger.run(
                    "system", lambda uow: uow.active_items(PR_CLAIM_OVERLAP)
                )
            ]

        assert await states() == ["snoozed"]
        await observe(ledger, opened(1, "other-branch", updated_at=LATER))  # a comment
        assert await states() == ["snoozed"]
        await record_files(ledger, 1, "src/x.py")  # the same files, read again
        assert await states() == ["snoozed"]


# Two lanes can claim the same issue using different supported references.


async def test_a_qualified_reference_to_a_held_issue_is_refused(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await start_lane(ledger, "first", "desktop", "branch-1", work_items=["#42"])
        with pytest.raises(LedgerError, match="already assigned") as plain:
            await start_lane(ledger, "second", "relay", "branch-2", work_items=["#42"])
        assert plain.value.code == "conflict"
        with pytest.raises(LedgerError, match="already assigned") as qualified:
            await start_lane(ledger, "third", "relay", "branch-3", work_items=[f"{REPO}#42"])
        assert qualified.value.code == "conflict"


async def test_the_same_number_in_another_repository_is_not_held(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, _):
        await start_lane(ledger, "first", "desktop", "branch-1", work_items=["#42"])
        await start_lane(ledger, "second", "relay", "branch-2", work_items=["other/repo#42"])


# A goal still counts a finished lane as the issue's active owner.


async def test_a_goal_does_not_count_a_finished_lane_as_the_issues_owner(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, store):
        await start_lane(ledger, "first", "desktop", "branch-1", work_items=["#42"])
        await observe(ledger, opened(1, "branch-1"))
        ready: dict[str, Any] = {"lane": "first", "pr": 1, "head_sha": HEAD, "checklist": []}
        await ledger.execute("worker:desktop", "lane_ready", "ready", ready)
        await observe(ledger, opened(1, "branch-1", "merged", LATER))
        # The finished lane released #42, so a new lane may take it.
        await start_lane(ledger, "second", "relay", "branch-2", work_items=["#42"])

        async with store.transaction() as tx:
            await tx.save_github_resource(REPO, ISSUES, "", verified((goal_issue(42, AT),)))
        for name, lane in (("new-owner", "second"), ("old-owner", "first")):
            text = f'every issue where state = open satisfies lane "{lane}"'
            await ledger.execute("orchestrator", "goal_set", name, {"name": name, "text": text})
        assert (await ledger.goal("orchestrator", "new-owner"))["done"] is True
        assert (await ledger.goal("orchestrator", "old-owner"))["done"] is False


async def test_a_merged_lane_without_a_checklist_still_owns_its_issue(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as (ledger, store):
        await start_lane(ledger, "first", "desktop", "branch-1", work_items=["#42"])
        await observe(ledger, opened(1, "branch-1"))
        await observe(ledger, opened(1, "branch-1", "merged", LATER))
        async with store.transaction() as tx:
            await tx.save_github_resource(REPO, ISSUES, "", verified((goal_issue(42, AT),)))
        text = 'every issue where state = open satisfies lane "first"'
        await ledger.execute("orchestrator", "goal_set", "owner", {"name": "owner", "text": text})
        assert (await ledger.goal("orchestrator", "owner"))["done"] is True


# Checklist reminders keep the previous recipient after a configuration change.


async def test_a_reminder_moves_to_its_owner_once_the_owner_is_a_configured_worker(
    tmp_path: Path,
) -> None:
    clock = FixedClock()
    before = frozenset({"codex"})
    after = frozenset({"codex", "claude"})
    steps = [{"step": "Verify", "owner": "claude", "ref": "fixture:verify"}]
    async with open_ledger(tmp_path, clock, before) as (ledger, _):
        await start_lane(ledger, "lane-codex", "codex", "b-codex")
        await observe(ledger, opened(1, "b-codex"))
        ready = {"lane": "lane-codex", "pr": 1, "head_sha": HEAD, "checklist": steps}
        await ledger.execute("orchestrator", "lane_ready", "ready", ready)
        await observe(ledger, opened(1, "b-codex", "merged", LATER))
        runner = ProjectRuntime(ledger, clock, tick_seconds=1, action_attempts=2, workers=before)
        clock.advance(24 * 3600)
        assert await runner.tick_if_due()
        _, items = await ledger.read_next("orchestrator", 0, 50, kind="checklist_reminder")
        [reminder] = items
        assert (reminder.role, reminder.context["owner"]) == ("orchestrator", "claude")
        published = reminder.context["published_at"]

    async with open_ledger(tmp_path, clock, after) as (ledger, _):
        runner = ProjectRuntime(ledger, clock, tick_seconds=1, action_attempts=2, workers=after)
        clock.advance(60)
        assert await runner.tick_if_due()
        _, items = await ledger.read_next("worker:claude", 0, 50, kind="checklist_reminder")
        assert [(item.role, item.context["owner"]) for item in items] == [
            ("worker:claude", "claude")
        ]
        assert items[0].context["published_at"] == published  # its daily schedule is kept


# Goal syntax errors report the wrong location with CR-only line endings.


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_a_goal_syntax_error_names_the_same_line_and_column_for_every_line_ending(
    separator: str,
) -> None:
    text = f"every issue where state=open{separator}satisfies state=pending"
    with pytest.raises(GoalSyntaxError) as error:
        parse_goal(text)
    assert text[error.value.position :].startswith("pending")
    assert (error.value.line, error.value.column) == (2, 17)
