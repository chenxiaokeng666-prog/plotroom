"""A shared worker's session is bound to one of that worker's lanes by the branch it reports.

The binding never grants: only the worker's own open lanes are candidates, and every command that
takes or implies a lane is held to the bound one. A client that reports nothing is read-only while
its worker holds several lanes.
"""

from __future__ import annotations

import itertools
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, cast

import pytest
from mcp import ClientSession

from fakes import FixedClock
from plotroom.adapters import switchboard as switchboard_adapter
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.adapters.switchboard import Switchboard
from plotroom.app.config import ConfigError, load_config
from plotroom.app.runtime import ProjectRuntime
from plotroom.app.serve import Daemon
from plotroom.app.session_intake import SessionIntake
from plotroom.core.actions import SWITCHBOARD_SEND
from plotroom.core.branch_updates import BRANCH_UPDATE_CONFLICT
from plotroom.core.budgets import record_budget_observations
from plotroom.core.catalog import build_catalog
from plotroom.core.checklists import Checklist, ChecklistStep
from plotroom.core.claims import Claim
from plotroom.core.events import LedgerError
from plotroom.core.github_projection import CHECKS, FILES, MAIN, GitHubResource
from plotroom.core.intake import SESSION_MESSAGE, TURN_REPORT, record_claude
from plotroom.core.lane_binding import SessionCheckout, keys_can_match
from plotroom.core.lanes import Lane
from plotroom.core.ledger import Ledger
from plotroom.core.main_red import JOB_LOGS
from plotroom.core.merge_controller import MERGE_REFUSAL
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.trigger_actions import SEND, DeliveryRoute, validate_action
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.core.work_items import IDLE_WORKER
from plotroom.core.worker_ci import PULL_HEAD_SHA, WORKER_CI_REFUSAL
from plotroom.ports.session_reader import SessionEvent
from plotroom.ports.usage_meter import UsageObservation
from plotroom.ports.work_items import WorkItem
from test_daemon import make_config, run_daemon, stop
from test_worker_ci import check, files, lane, pull

REPO = "fixture/repo"
NOW = "2026-12-03T12:00:00.000000Z"
AGENT = "worker:agent"
ORCHESTRATOR = "orchestrator"
HEAD_A, HEAD_B, HEAD_P = "a" * 40, "b" * 40, "c" * 40
WORKERS = frozenset({"agent", "peer", "solo"})
SHARED = frozenset({"agent"})


def on(branch: str, **fields: Any) -> SessionCheckout:
    """A session in a linked worktree on ``branch``."""
    return SessionCheckout("worktree", "/work/tree", branch, **fields)


IN_A, IN_B = on("feature/a"), on("feature/b")


# --- which branch keys can meet -------------------------------------------------------------


@pytest.mark.parametrize(
    ("left", "right", "meet"),
    [
        ("sprint/a*", "sprint/b*", False),
        ("sprint/*", "sprint/a*", True),
        ("*/a", "sprint/*", True),
        ("sprint/?", "sprint/ab", False),
        ("sprint/[ab]", "sprint/[bc]", True),
        ("sprint/[ab]", "sprint/[!ab]", False),
        ("sprint/[a-c]x", "sprint/[d-f]x", False),
        ("x[", "x[", True),  # an unclosed "[" is itself
        ("x[]a]", "x]", True),  # a leading "]" is a member of the class
        ("x[z-a]", "x*", False),  # an empty range matches nothing
        ("*a*", "*b*", True),
        ("a*", "b*", False),
        ("*", "anything", True),
    ],
)
def test_two_patterns_meet_when_some_branch_matches_both(left: str, right: str, meet: bool) -> None:
    assert keys_can_match(left, True, right, True) is meet
    assert keys_can_match(right, True, left, True) is meet


def test_a_branch_name_is_taken_literally() -> None:
    assert not keys_can_match("feature/?", False, "feature/a", False)
    assert keys_can_match("feature/a", False, "feature/?", True)
    assert not keys_can_match("feature/*", False, "feature/a*b", True)


def test_pattern_overlap_agrees_with_fnmatch_on_every_short_pattern() -> None:
    units = ["a", "b", "?", "*", "[ab]", "[!a]", "[a-b]", "[b-a]", "[", "]"]
    patterns = sorted({"".join(pair) for pair in itertools.product(["", *units], repeat=2)} - {""})
    strings = [
        "".join(chars) for size in range(5) for chars in itertools.product("abz[]!", repeat=size)
    ]
    matched = {p: frozenset(s for s in strings if fnmatchcase(s, p)) for p in patterns}
    wrong = [
        (left, right)
        for left, right in itertools.combinations_with_replacement(patterns, 2)
        if keys_can_match(left, True, right, True) is matched[left].isdisjoint(matched[right])
    ]
    assert wrong == []


# --- a ledger with a shared worker's two lanes and another worker's one ------------------------


@asynccontextmanager
async def open_ledger(
    directory: Path,
    *,
    shared: frozenset[str] = SHARED,
    routes: dict[str, DeliveryRoute] | None = None,
    clock: FixedClock | None = None,
) -> AsyncGenerator[Ledger]:
    store = SqliteStore("fixture", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(
            WORKERS, shared_workers=shared, github_repository=REPO, delivery_routes=routes
        ),
        clock or FixedClock(datetime.fromisoformat(NOW)),
        github_repository=REPO,
        merge_gate_policy=GatePolicy(ignore_checks=("Merge gate",)),
        drain_enabled=True,
    )
    ledger.start()
    try:
        await ledger.set_github_error(None)
        yield ledger
    finally:
        await ledger.stop()
        await store.close()


async def seed(ledger: Ledger, *lanes: Lane) -> None:
    async def write(uow: UnitOfWork) -> None:
        for entry in lanes:
            await uow.save_lane(entry)

    await ledger.run("system", write)


def two_lanes() -> tuple[Lane, ...]:
    return (
        lane("a", "agent", "feature/a"),
        lane("b", "agent", "feature/b"),
        lane("p", "peer", "feature/p"),
    )


async def seed_pulls(ledger: Ledger) -> None:
    """PRs 5, 6 and 7 on the branches of lanes a, b and p, each with a failed job and its log."""

    async def write(uow: UnitOfWork) -> None:
        for number, branch, head, job in (
            (5, "feature/a", HEAD_A, 12),
            (6, "feature/b", HEAD_B, 22),
            (7, "feature/p", HEAD_P, 32),
        ):
            await uow.save_pull_request(pull(number, branch, head))
            failed = check(job, "check", "failure", head=head, pulls=[number])
            await uow.save_github_resource(REPO, CHECKS, head, GitHubResource((failed,), as_of=NOW))
            kept = {PULL_HEAD_SHA: head, "job": job, "truncated": False, "bytes": 4, "text": "boom"}
            await uow.save_github_resource(
                REPO, JOB_LOGS, str(job), GitHubResource((), attributes=kept)
            )

    await ledger.run("system", write)


async def refusal(call: Awaitable[Any]) -> str:
    with pytest.raises(LedgerError) as refused:
        await call
    assert refused.value.code == "forbidden", refused.value.message
    return refused.value.message


async def stored(ledger: Ledger, lane_id: str) -> tuple[Any, ...]:
    async def read(uow: UnitOfWork) -> tuple[Any, ...]:
        return (
            await uow.find_lane(lane_id),
            await uow.lane_claims(lane_id),
            await uow.find_checklist(lane_id),
        )

    return await ledger.run("system", read)


# --- every command that takes or implies a lane -----------------------------------------------

type Arguments = Callable[[str], dict[str, Any]]
PULL_OF = {"a": (5, HEAD_A), "b": (6, HEAD_B)}
LANE_COMMANDS: dict[str, Arguments] = {
    "claim": lambda x: {"lane": x, "globs": [f"src/{x}/new/**"], "reason": "the work"},
    "release": lambda x: {"lane": x, "globs": [f"src/{x}/**"]},
    "lane_update": lambda x: {"lane": x, "waiting_on": "orchestrator"},
    "lane_ready": lambda x: {"lane": x, "pr": PULL_OF[x][0], "head_sha": PULL_OF[x][1]},
    "checklist_done": lambda x: {"lane": x, "step": "ship", "ref": "done"},
    "deploy_report": lambda x: {
        "lane": x,
        "environment": "staging",
        "sha": "d" * 40,
        "state": "success",
    },
    "run_report": lambda x: {"lane": x, "run_id": f"run-{x}", "state": "succeeded"},
}


async def prepare(ledger: Ledger, command: str) -> None:
    """Lanes a and b alike, so that ``command`` succeeds on whichever its session is bound to."""
    await seed(ledger, *two_lanes())
    await seed_pulls(ledger)

    async def write(uow: UnitOfWork) -> None:
        await uow.save_claims([Claim(x, f"src/{x}/**", "held") for x in ("a", "b")])
        if command == "checklist_done":
            for x, (number, head) in PULL_OF.items():
                steps = (ChecklistStep("ship", "agent", "ref"),)
                await uow.save_checklist(
                    Checklist(x, 1, REPO, f"feature/{x}", number, head, "active", steps)
                )

    await ledger.run("system", write)


def test_every_command_a_worker_may_run_is_held_to_the_bound_lane_here() -> None:
    catalog = build_catalog(WORKERS)
    commands = {
        name for name in catalog.commands.names if catalog.writer_rules.rule_for(name, "worker")
    }
    assert commands == {*LANE_COMMANDS, "ack"}  # ack and ingest have their own tests below


@pytest.mark.parametrize("command", LANE_COMMANDS)
async def test_a_bound_session_may_not_run_a_command_on_a_sibling_lane(
    tmp_path: Path, command: str
) -> None:
    arguments = LANE_COMMANDS[command]
    async with open_ledger(tmp_path) as ledger:
        await prepare(ledger, command)
        before, head = await stored(ledger, "b"), await ledger.head_seq()
        message = await refusal(
            ledger.execute(AGENT, command, "sibling", arguments("b"), checkout=IN_A)
        )
        assert "bound to lane 'a' by its branch 'feature/a'" in message
        assert (await stored(ledger, "b"), await ledger.head_seq()) == (before, head)
        await ledger.execute(AGENT, command, "own", arguments("a"), checkout=IN_A)
        await ledger.execute(AGENT, command, "other", arguments("b"), checkout=IN_B)


@pytest.mark.parametrize("command", LANE_COMMANDS)
async def test_an_older_client_of_a_worker_with_several_lanes_is_read_only(
    tmp_path: Path, command: str
) -> None:
    async with open_ledger(tmp_path, shared=frozenset()) as ledger:
        await prepare(ledger, command)
        head = await ledger.head_seq()
        for target in ("a", "b"):
            message = await refusal(
                ledger.execute(AGENT, command, target, LANE_COMMANDS[command](target))
            )
            assert "read-only until it reports a binding" in message
            assert "pre-0.4.0 client: restart the session" in message
            assert "send a new request_id" not in message
        assert await ledger.head_seq() == head


async def test_an_older_client_with_several_lanes_still_reads(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        await seed_pulls(ledger)
        for number, job in ((5, 12), (6, 22)):
            assert (await ledger.read_pull_ci(AGENT, number)).number == number
            assert (await ledger.read_job_log(AGENT, job))[PULL_HEAD_SHA]
        assert {entry.id for entry in (await ledger.read_board(AGENT))[3]} == {"a", "b"}
        assert await refusal(ledger.read_pull_ci(AGENT, 7)) == WORKER_CI_REFUSAL
        report = SessionEvent(TURN_REPORT, "session", "report", turn_index=1)
        assert "read-only until it reports a binding" in await refusal(ledger.ingest(AGENT, report))
        direct = ledger.run(AGENT, lambda uow: record_claude(uow, report))
        assert "read-only until it reports a binding" in await refusal(direct)


@pytest.mark.parametrize(
    ("shared", "checkout"),
    [
        (frozenset[str](), None),
        (SHARED, None),
        (frozenset[str](), SessionCheckout("main", "/work/repo")),
        (frozenset[str](), SessionCheckout("none")),
        (frozenset[str](), on("some/other-branch")),
    ],
)
async def test_a_worker_with_one_lane_behaves_as_before(
    tmp_path: Path, shared: frozenset[str], checkout: SessionCheckout | None
) -> None:
    async with open_ledger(tmp_path, shared=shared) as ledger:
        await seed(ledger, lane("a", "agent", "feature/a"))
        await seed_pulls(ledger)
        await ledger.execute(AGENT, "claim", "c", LANE_COMMANDS["claim"]("a"), checkout=checkout)
        assert (await ledger.read_pull_ci(AGENT, 5, checkout=checkout)).number == 5
        report = SessionEvent(TURN_REPORT, "session", "report", turn_index=1)
        recorded = await ledger.ingest(AGENT, report, lane="b", checkout=checkout)
        assert recorded.event.lane_id == "a", "an unscoped worker's lane argument is not read"
        with pytest.raises(LedgerError, match="does not own the target"):
            await ledger.execute(
                AGENT, "claim", "d", {"lane": "x", "globs": ["a"], "reason": "r"}, checkout=checkout
            )


UNBOUND = [
    (SessionCheckout("detached", "/work/tree"), "detached HEAD"),
    (SessionCheckout("main", "/work/repo"), "main checkout only"),
    (SessionCheckout("none"), "not a git checkout"),
    (SessionCheckout("unreadable"), "unreadable"),
    (on("main"), "'main' is the default branch"),
    (on("feature/none"), "no lane of this worker matches its branch 'feature/none'"),
    (on("feature/p"), "no lane of this worker matches its branch 'feature/p'"),
    (on("sprint/both"), "its branch 'sprint/both' matches lanes 'c' and 'd'"),
]


@pytest.mark.parametrize(("checkout", "why"), UNBOUND, ids=[why for _, why in UNBOUND])
async def test_an_unbound_session_reads_the_board_and_does_nothing_else(
    tmp_path: Path, checkout: SessionCheckout, why: str
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(
            ledger,
            *two_lanes(),
            # Keys lane_start would refuse, as lanes older than that rule could hold them.
            lane("c", "agent", "x/c", branch_pattern="sprint/*"),
            lane("d", "agent", "x/d", branch_pattern="*/both"),
            lane("m", "agent", "main"),
        )
        await seed_pulls(ledger)
        item = await worker_item(ledger, MERGE_REFUSAL, None)
        head = await ledger.head_seq()
        report = SessionEvent(TURN_REPORT, "session", "report", turn_index=1)
        refused = [
            ledger.execute(AGENT, "claim", "c", LANE_COMMANDS["claim"]("a"), checkout=checkout),
            ledger.execute(AGENT, "ack", "k", {"item": item}, checkout=checkout),
            ledger.ingest(AGENT, report, checkout=checkout),
        ]
        for call in refused:
            message = await refusal(call)
            assert "bound to no lane" in message
            assert why in message
        reads = [
            await refusal(ledger.read_pull_ci(AGENT, number, checkout=checkout))
            for number in (5, 7, 999)
        ]
        reads += [
            await refusal(ledger.read_job_log(AGENT, job, checkout=checkout))
            for job in (12, 32, 999)
        ]
        assert len(set(reads)) == 1, "the same text whether or not the PR or job exists"
        assert reads[0].startswith(WORKER_CI_REFUSAL)
        assert why in reads[0]
        assert await ledger.head_seq() == head
        assert len((await ledger.read_board(AGENT))[3]) == 5


async def test_a_bound_session_reads_only_the_ci_of_its_own_lane(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        await seed_pulls(ledger)
        assert (await ledger.read_pull_ci(AGENT, 5, checkout=IN_A)).number == 5
        assert (await ledger.read_job_log(AGENT, 12, checkout=IN_A))[PULL_HEAD_SHA] == HEAD_A
        reads = [await refusal(ledger.read_pull_ci(AGENT, n, checkout=IN_A)) for n in (6, 7, 999)]
        reads += [await refusal(ledger.read_job_log(AGENT, j, checkout=IN_A)) for j in (22, 32, 9)]
        assert len(set(reads)) == 1
        assert reads[0].startswith(WORKER_CI_REFUSAL)
        assert "bound to lane 'a' by its branch 'feature/a'" in reads[0]
        # The clerk and orchestrator are never scoped, whatever they report.
        assert (await ledger.read_pull_ci("clerk", 6, checkout=IN_A)).number == 6


@pytest.mark.parametrize(
    ("name", "conclusion", "code", "reason"),
    [
        ("check", "cancelled", "forbidden", "Job did not fail (cancelled)."),
        ("check", "success", "forbidden", "Job did not fail (success)."),
        ("Merge gate", "failure", "forbidden", "This check is ignored by ignore_checks."),
        ("check", None, "forbidden", "Job completion has not been recorded yet."),
        ("check", "timed_out", "not_found", "No log has been recorded for this job yet."),
    ],
)
async def test_owned_job_log_refusals_explain_why_without_exposing_foreign_jobs(
    tmp_path: Path, name: str, conclusion: str | None, code: str, reason: str
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        await seed_pulls(ledger)
        recorded = check(40, name, conclusion, pulls=[5])
        failed = check(12, "check", "failure", pulls=[5])
        await ledger.run(
            "system",
            lambda uow: uow.save_github_resource(
                REPO, CHECKS, HEAD_A, GitHubResource((failed, recorded), as_of=NOW)
            ),
        )

        ownership = await refusal(ledger.read_pull_ci(AGENT, 5, checkout=IN_B))
        for job in (12, 40, 999):
            assert await refusal(ledger.read_job_log(AGENT, job, checkout=IN_B)) == ownership
        assert (await ledger.read_job_log(AGENT, 12, checkout=IN_A))["text"] == "boom"

        with pytest.raises(LedgerError) as error:
            await ledger.read_job_log(AGENT, 40, checkout=IN_A)
        assert error.value.code == code
        assert reason in str(error.value)
        if conclusion in (None, "timed_out"):
            assert "try again after the next github read." in str(error.value).lower()


@pytest.mark.parametrize(
    ("conclusion", "reason"),
    [
        ("cancelled", "Job did not fail (cancelled)."),
        ("failure", "The recorded job was not selected for log retention."),
    ],
)
async def test_an_older_same_name_check_can_be_identified_on_the_owned_head(
    tmp_path: Path, conclusion: str, reason: str
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        await seed_pulls(ledger)
        attempts = (
            check(41, "check", conclusion, pulls=[5]),
            check(42, "check", "failure", pulls=[5]),
        )
        checks = tuple(replace(row, details={**row.details, "app_id": 1}) for row in attempts)
        await ledger.run(
            "system",
            lambda uow: uow.save_github_resource(
                REPO, CHECKS, HEAD_A, GitHubResource(checks, as_of=NOW)
            ),
        )

        assert await refusal(ledger.read_job_log(AGENT, 41, checkout=IN_A)) == reason
        assert await refusal(ledger.read_job_log(AGENT, 41, checkout=IN_B)) == await refusal(
            ledger.read_job_log(AGENT, 999, checkout=IN_B)
        )


async def test_a_claim_on_an_unmatched_branch_counts_only_for_the_bound_lane(
    tmp_path: Path,
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())

        async def write(uow: UnitOfWork) -> None:
            await uow.save_claims([Claim("b", "src/b/**", "b's")])
            await uow.save_pull_request(pull(9, "other/branch", HEAD_A))
            await uow.save_github_resource(REPO, FILES, "9", files(9, HEAD_A, "src/b/x.py"))

        await ledger.run("system", write)
        assert (await ledger.read_pull_ci(AGENT, 9)).number == 9
        assert (await ledger.read_pull_ci(AGENT, 9, checkout=IN_B)).number == 9
        await refusal(ledger.read_pull_ci(AGENT, 9, checkout=IN_A))


async def test_another_workers_lane_is_never_a_candidate(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes(), lane("p2", "peer", "feature/a"))
        # The peer's lane on the same branch neither binds nor makes the match ambiguous.
        await ledger.execute(AGENT, "claim", "c", LANE_COMMANDS["claim"]("a"), checkout=IN_A)
        before = await stored(ledger, "p")
        for checkout in (IN_A, on("feature/p")):
            await refusal(
                ledger.execute(
                    AGENT, "claim", "p", {**LANE_COMMANDS["claim"]("p")}, checkout=checkout
                )
            )
        assert await stored(ledger, "p") == before


@pytest.mark.parametrize(
    ("stored_branch", "reported", "default"),
    [
        ("trunk", None, "trunk"),
        (None, "develop", "develop"),
        ("trunk", "develop", "develop"),
        (None, None, "master"),
        (None, None, "main"),
    ],
)
async def test_the_default_branch_binds_nothing(
    tmp_path: Path, stored_branch: str | None, reported: str | None, default: str
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, lane("a", "agent", default))
        if stored_branch is not None:
            resource = GitHubResource((), attributes={"branch": stored_branch})
            await ledger.run(
                "system", lambda uow: uow.save_github_resource(REPO, MAIN, "", resource)
            )
        checkout = on(default, default_branch=reported)
        call = ledger.execute(AGENT, "claim", "c", LANE_COMMANDS["claim"]("a"), checkout=checkout)
        assert "is the default branch" in await refusal(call)


async def test_a_named_default_branch_replaces_the_assumed_ones(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, lane("a", "agent", "master"))
        checkout = on("master", default_branch="trunk")
        await ledger.execute(AGENT, "claim", "c", LANE_COMMANDS["claim"]("a"), checkout=checkout)


async def test_a_colliding_request_id_replays_nothing_of_a_sibling_lane(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        first = await ledger.execute(
            AGENT, "claim", "r", LANE_COMMANDS["claim"]("a"), checkout=IN_A
        )
        before = await stored(ledger, "b")
        message = await refusal(
            ledger.execute(AGENT, "claim", "r", LANE_COMMANDS["claim"]("b"), checkout=IN_B)
        )
        assert "bound to lane 'b'" in message
        assert "send a new request_id" in message
        assert await stored(ledger, "b") == before
        again = await ledger.execute(
            AGENT, "claim", "r", LANE_COMMANDS["claim"]("a"), checkout=IN_A
        )
        assert (again.replayed, again.result) == (True, first.result)
        await ledger.execute(AGENT, "claim", "r2", LANE_COMMANDS["claim"]("b"), checkout=IN_B)


async def test_a_bound_session_may_not_report_a_run_budgeted_to_a_sibling_lane(
    tmp_path: Path,
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        budget = {
            "run": "eval-b",
            "lane": "b",
            "cap_usd": 5.0,
            "provider": "fixture",
            "key_scope": "staging",
        }
        await ledger.execute(ORCHESTRATOR, "budget_open", "open", budget)
        report = {"lane": "a", "run_id": "eval-b", "state": "running"}
        head = await ledger.head_seq()
        message = await refusal(ledger.execute(AGENT, "run_report", "a", report, checkout=IN_A))
        assert "bound to lane 'a' by its branch 'feature/a'" in message
        assert "the run is another lane's" in message
        assert await ledger.head_seq() == head
        await ledger.execute(AGENT, "run_report", "b", {**report, "lane": "b"}, checkout=IN_B)


# --- items and reports ------------------------------------------------------------------------


async def worker_item(ledger: Ledger, kind: str, about: str | None) -> str:
    context: dict[str, Any] = {"number": 1} if about is None else {"lane": about}

    async def raise_it(uow: UnitOfWork) -> str:
        return (await uow.raise_item(kind, f"{kind}-{about}", AGENT, context)).id

    return await ledger.run("system", raise_it)


@pytest.mark.parametrize("kind", [MERGE_REFUSAL, BRANCH_UPDATE_CONFLICT])
async def test_a_bound_session_may_not_acknowledge_an_item_about_a_sibling_lane(
    tmp_path: Path, kind: str
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes(), lane("old", "agent", "feature/old", state="archived"))
        about_b = await worker_item(ledger, kind, "b")
        before = await ledger.read_open_item(AGENT, about_b)
        message = await refusal(ledger.execute(AGENT, "ack", "k", {"item": about_b}, checkout=IN_A))
        assert "bound to lane 'a' by its branch 'feature/a'" in message
        await refusal(ledger.execute(AGENT, "ack", "n", {"item": about_b}))
        assert await ledger.read_open_item(AGENT, about_b) == before
        assert (await ledger.execute(AGENT, "ack", "k", {"item": about_b}, checkout=IN_B)).result[
            "changed"
        ]
        # The sibling's session may not replay that receipt either.
        assert "send a new request_id" in await refusal(
            ledger.execute(AGENT, "ack", "k", {"item": about_b}, checkout=IN_A)
        )
        # One naming no lane, or one that is over, is the whole worker's.
        for about in (None, "old"):
            item = await worker_item(ledger, kind, about)
            done = await ledger.execute(AGENT, "ack", f"w-{about}", {"item": item}, checkout=IN_A)
            assert done.result["changed"]


async def test_a_bound_sessions_reports_go_to_its_lane_only(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, *two_lanes())
        report = SessionEvent(TURN_REPORT, "session", "report", turn_index=1)
        message = SessionEvent(SESSION_MESSAGE, "session", "hello", upstream_id="m1")
        for event in (report, message):
            head = await ledger.head_seq()
            refused = await refusal(ledger.ingest(AGENT, event, lane="b", checkout=IN_A))
            assert "bound to lane 'a' by its branch 'feature/a'" in refused
            assert await ledger.head_seq() == head
        assert (await ledger.ingest(AGENT, report, checkout=IN_A)).event.lane_id == "a"
        assert (await ledger.ingest(AGENT, message, lane="b", checkout=IN_B)).event.lane_id == "b"
        # What lane b recorded cannot be taken over by lane a's session.
        head = await ledger.head_seq()
        await refusal(ledger.ingest(AGENT, message, checkout=IN_A))
        assert await ledger.head_seq() == head


def desktop_events(session_id: str) -> tuple[SessionEvent, ...]:
    return (
        SessionEvent(TURN_REPORT, session_id, "report", turn_index=1),
        SessionEvent(SESSION_MESSAGE, session_id, "hello", upstream_id="m1"),
    )


class _Reader:
    def __init__(self) -> None:
        self.accepted: list[str] = []

    async def read(self, session_id: str) -> tuple[SessionEvent, ...]:
        return desktop_events(session_id)

    def accept(self, session_id: str) -> None:
        self.accepted.append(session_id)


async def test_a_desktop_session_of_a_worker_with_several_lanes_is_recorded_on_none(
    tmp_path: Path,
) -> None:
    async with open_ledger(tmp_path) as ledger:
        reader = _Reader()
        intake = SessionIntake(ledger, reader, {"session": "agent"}, 1)
        await intake.poll()
        assert reader.accepted == [], "with no lane the observation waits, as before"
        await seed(ledger, *two_lanes())
        await intake.poll()
        assert reader.accepted == ["session"]
        events = [e for e in await ledger.events_after(0) if e.source == "claude"]
        assert [e.lane_id for e in events] == [None, None]


# The worker's own report of what the reader saw first, by a session that is still scoped, and by
# the two that stop being scoped once the sibling lane is gone.
@pytest.mark.parametrize(
    ("shared", "checkout", "archived"),
    [
        (SHARED, IN_A, False),
        (SHARED, IN_A, True),
        (frozenset[str](), None, True),
        (frozenset[str](), IN_A, True),
    ],
    ids=["bound", "bound-after-archive", "older-client-after-archive", "unflagged-after-archive"],
)
async def test_a_report_the_desktop_reader_recorded_first_can_still_be_reported(
    tmp_path: Path, shared: frozenset[str], checkout: SessionCheckout | None, archived: bool
) -> None:
    async with open_ledger(tmp_path, shared=shared) as ledger:
        await seed(ledger, *two_lanes())
        await SessionIntake(ledger, _Reader(), {"session": "agent"}, 1).poll()
        recorded = [e.id for e in await ledger.events_after(0) if e.source == "claude"]
        if archived:
            await ledger.execute(ORCHESTRATOR, "lane_archive", "archive", {"lane": "b"})
        for event, known in zip(desktop_events("session"), recorded, strict=True):
            again = await ledger.ingest(AGENT, event, session_worker="agent", checkout=checkout)
            assert (again.created, again.event.id) == (False, known)


# The turn report and the session message are refused by separate branches.
@pytest.mark.parametrize("event", desktop_events("elsewhere"), ids=["turn-report", "message"])
async def test_a_report_on_no_lane_from_another_session_is_not_a_workers(
    tmp_path: Path, event: SessionEvent
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await seed(ledger, lane("a", "agent", "feature/a"))
        await ledger.ingest(ORCHESTRATOR, event)
        assert "already recorded on another lane" in await refusal(ledger.ingest(AGENT, event))


# --- many lanes per worker ----------------------------------------------------------------------


async def start(
    ledger: Ledger, lane_id: str, branch: str, worker: str = "agent", pattern: str | None = None
) -> None:
    arguments: dict[str, Any] = {
        "lane": lane_id,
        "worker": worker,
        "branch": branch,
        "work_items": [],
    }
    if pattern is not None:
        arguments["branch_pattern"] = pattern
    await ledger.execute(ORCHESTRATOR, "lane_start", f"start-{lane_id}", arguments)


@pytest.mark.parametrize(
    ("branch", "pattern"),
    [
        ("feature/a", None),
        ("feature/z", "feature/*"),  # the pattern takes the held branch
        ("sprint/a1", None),  # the held pattern takes the branch
        ("feature/z", "sprint/a*"),  # two patterns meet
        ("feature/z", "*"),
    ],
)
async def test_lane_start_refuses_a_worker_two_lanes_that_could_match_one_branch(
    tmp_path: Path, branch: str, pattern: str | None
) -> None:
    async with open_ledger(tmp_path) as ledger:
        await start(ledger, "held", "feature/a")
        await start(ledger, "globbed", "feature/g", pattern="sprint/*")
        with pytest.raises(LedgerError) as refused:
            await start(ledger, "new", branch, pattern=pattern)
        assert refused.value.code == "conflict"
        assert refused.value.message.startswith("worker already has a lane")
        assert "'held'" in refused.value.message or "'globbed'" in refused.value.message
        # Another worker's lanes are no concern of this rule.
        await start(ledger, "theirs", branch, worker="peer", pattern=pattern)


async def test_a_worker_holds_lanes_whose_keys_cannot_meet(tmp_path: Path) -> None:
    async with open_ledger(tmp_path) as ledger:
        await start(ledger, "one", "feature/a", pattern="sprint/a*")
        await start(ledger, "two", "feature/b", pattern="sprint/b*")
        await start(ledger, "three", "feature/c")
        await ledger.execute(ORCHESTRATOR, "lane_archive", "gone", {"lane": "three"})
        await start(ledger, "again", "feature/c")


async def test_a_worker_with_several_lanes_is_not_idle_and_names_no_lane_by_itself(
    tmp_path: Path,
) -> None:
    routes = {"agent": DeliveryRoute("claude", "fixture-session")}
    async with open_ledger(tmp_path, routes=routes) as ledger:
        await ledger.run("system", lambda uow: uow.replace_work_items((WorkItem("1", "ticket"),)))
        await start(ledger, "one", "feature/a")

        async def send_lane(uow: UnitOfWork) -> str | None:
            action = {SEND: {"worker": "agent", "text": "hello"}}
            return (await validate_action(uow, action, routes))[2]

        assert await ledger.run("system", send_lane) == "one"
        await start(ledger, "two", "feature/b")
        assert await ledger.run("system", send_lane) is None
        _, items = await ledger.read_next(ORCHESTRATOR, 0, 100)
        idle = {item.subject_ref for item in items if item.kind == IDLE_WORKER}
        assert "agent" not in idle


@pytest.mark.parametrize("channel", ["claude", "switchboard"])
async def test_a_cap_stop_reaches_a_workers_second_lane(
    tmp_path: Path, channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def relay(
        _session: ClientSession, _name: str, arguments: dict[str, Any], _read: float = 5
    ) -> dict[str, Any]:
        sent.append(arguments["body"])
        return {"id": 1, "to": arguments["to"]}

    monkeypatch.setattr(switchboard_adapter, "call_relay", relay)
    routes = {
        "agent": DeliveryRoute("claude" if channel == "claude" else "switchboard", "fixture-peer")
    }
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with open_ledger(tmp_path, routes=routes, clock=clock) as ledger:
        await start(ledger, "one", "feature/a")
        await start(ledger, "two", "feature/b")
        budget = {
            "run": "run",
            "lane": "two",
            "cap_usd": 0.1,
            "provider": "fixture",
            "key_scope": "staging",
        }
        await ledger.execute(ORCHESTRATOR, "budget_open", "open", budget)
        reading = UsageObservation("fixture", "run", 0.1, clock.now())
        await ledger.run("system", lambda uow: record_budget_observations(uow, (reading,)))
        switchboard = Switchboard(ledger, "fixture", ("unused",), {})
        switchboard._session = cast(ClientSession, object())  # pyright: ignore[reportPrivateUsage]
        runner = ProjectRuntime(
            ledger,
            clock,
            tick_seconds=60,
            action_attempts=1,
            delivery_routes=routes,
            handlers={SWITCHBOARD_SEND: switchboard.send},
        )
        assert await runner.run_one_action()
        if channel == "claude":
            lease = (await ledger.execute("drain", "outbox_lease", "l", {})).result["lease"]
            assert lease["text"] == "stop"
        else:
            [body] = sent
            assert "stop" in body


async def test_the_brief_names_a_workers_own_claims_only_when_it_holds_one_lane(
    tmp_path: Path,
) -> None:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(WORKERS), FixedClock())
    ledger.start()
    try:
        await seed(ledger, lane("a", "agent", "feature/a"))
        assert (await store.read_brief_claims("agent"))[0] == "a"
        await seed(ledger, lane("b", "agent", "feature/b"))
        assert (await store.read_brief_claims("agent"))[0] is None
    finally:
        await ledger.stop()
        await store.close()


# --- configuration --------------------------------------------------------------------------------


def test_a_worker_is_declared_shared_with_a_boolean(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "[projects.demo.workers.agent]\nshared = true\n"
        "[projects.demo.workers.solo]\nshared = false\n"
        "[projects.demo.workers.peer]\n[projects.other]\n"
    )
    assert load_config(config, {}).shared_workers == {"demo": SHARED, "other": frozenset()}
    config.write_text('[projects.demo.workers.agent]\nshared = "yes"\n')
    with pytest.raises(ConfigError, match=r"workers\.agent\.shared must be a boolean"):
        load_config(config, {})


@pytest.mark.usefixtures("token_home")
async def test_the_daemon_scopes_a_worker_declared_shared(tmp_path: Path) -> None:
    config = replace(
        make_config(tmp_path, "demo"),
        workers={"demo": SHARED},
        shared_workers={"demo": SHARED},
    )
    daemon = Daemon(config)
    task, _ = await run_daemon(daemon)
    try:
        ledger = daemon.ledgers["demo"]
        await start(ledger, "a", "feature/a")
        main = SessionCheckout("main", "/work/repo")
        call = ledger.execute(AGENT, "claim", "c", LANE_COMMANDS["claim"]("a"), checkout=main)
        assert "main checkout only" in await refusal(call)
    finally:
        await stop(daemon, task)
