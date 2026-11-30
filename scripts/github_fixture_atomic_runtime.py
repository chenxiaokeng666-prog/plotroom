"""Synthetic projection exercise through the local ProjectRuntime."""

import asyncio
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from github_fixture_acceptance import REPO, require
from github_fixture_branch_update import read_record, record
from github_fixture_observer import require_private

from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.clock import SystemClock
from plotroom.app.lock import DataDirLock
from plotroom.app.runtime import ProjectRuntime
from plotroom.core.branch_updates import BRANCH_UPDATE_RECONCILIATION, BRANCH_UPDATED
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import PULL_REQUESTS, FetchCursor, PullRequest
from plotroom.core.github_projection import (
    CHECKS,
    COMMIT_STATUSES,
    LABELS,
    MAIN,
    MAIN_CI,
    PULL_TEXT,
    THREADS,
    GitHubRecord,
    GitHubResource,
)
from plotroom.core.ledger import Ledger
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.merge_overlap import PULL_COMPARISON
from plotroom.core.unit_of_work import UnitOfWork

if TYPE_CHECKING:
    from github_fixture_atomic_update import Scope, Wire


async def seed(ledger: Ledger, s: Scope) -> None:
    """Projected default base, CI, and stale overlap are deliberately synthetic."""

    async def write(uow: UnitOfWork) -> None:
        now = format_time(uow.now())
        branch = s.head_ref.removeprefix("refs/heads/")
        await uow.save_pull_request(
            PullRequest(REPO, s.number, branch, s.head, REPO, "open", now, now, True, 1)
        )
        await uow.save_fetch_cursor(REPO, PULL_REQUESTS, FetchCursor(now, now, 1))
        pins = {"head_sha": s.head, "pull_version": 1, "pull_updated_at": now}
        base = s.base_ref.removeprefix("refs/heads/")
        refs = {"head_sha": s.base, "branch": base}
        comparison = {
            **pins,
            "branch": base,
            "main_tip": s.base,
            "merge_base": s.ancestor,
            "pull_paths": ["README.md"],
            "main_paths": ["README.md"],
        }
        check = GitHubRecord(
            "1",
            "check_run",
            {
                "id": 1,
                "name": "fixture",
                "head_sha": s.head,
                "status": "completed",
                "conclusion": "success",
            },
        )
        run = GitHubRecord(
            "1/1",
            "workflow_run",
            {
                "id": 1,
                "head_sha": s.base,
                "status": "completed",
                "conclusion": "success",
            },
        )
        number = str(s.number)
        for resource, scope, value in (
            (CHECKS, s.head, GitHubResource((check,), as_of=now)),
            (
                COMMIT_STATUSES,
                s.head,
                GitHubResource(
                    (),
                    attributes={"repository": REPO, "head_sha": s.head, "checks_generation": 0},
                    as_of=now,
                ),
            ),
            (MAIN, "", GitHubResource((), attributes=refs, as_of=now)),
            (
                MAIN_CI,
                "",
                GitHubResource((run,), attributes={**refs, "workflow": "ci.yml"}, as_of=now),
            ),
            (THREADS, number, GitHubResource((), attributes=pins, as_of=now)),
            (
                PULL_COMPARISON,
                number,
                GitHubResource((), attributes=comparison, as_of=now),
            ),
            (
                PULL_TEXT,
                number,
                GitHubResource(
                    (),
                    attributes={
                        **pins,
                        "body": "",
                        "commit_count": 1,
                        "commit_messages": ["Refs"],
                    },
                    as_of=now,
                ),
            ),
            (
                LABELS,
                number,
                GitHubResource(
                    (),
                    attributes={**pins, "labels": {}, "label_provenance": {}},
                    as_of=now,
                ),
            ),
        ):
            await uow.save_github_resource(REPO, resource, scope, value)

    await ledger.run("system", write)


@dataclass(frozen=True)
class Turn:
    updated: int
    pending: bool
    reconciliation: bool


async def run_fixture_turn(
    scope: Scope,
    root: Path,
    wire: Wire,
    *,
    first: bool,
) -> Turn:
    """Run one bounded runtime turn. Restart mode cannot issue any provider write."""
    require(
        wire.allow_writes is first
        and wire.scope == scope
        and wire.attempt_path == root / "prepared.json",
        "fixture runtime and write authorization differ",
    )
    require_private(root, True)
    marker = root / "scope.json"
    stamp = {"version": 1, "projection": "synthetic-scratch-base", **asdict(scope)}
    with DataDirLock(root):
        if first:
            names = await asyncio.to_thread(lambda: {p.name for p in root.iterdir()})
            require(
                names == {"plotroom.lock"},
                "initial runtime state directory must be fresh",
            )
            record(marker, stamp)
        else:
            require(
                marker.is_file() and (root / "demo.db").is_file() and read_record(marker) == stamp,
                "recovery requires the original runtime state",
            )
        clock = SystemClock()
        store = SqliteStore("demo", root)
        await store.migrate()
        ledger = Ledger(
            store,
            build_catalog(github_repository=REPO),
            clock,
            github_repository=REPO,
            merge_gate_policy=GatePolicy(1, ci_workflow="ci.yml"),
        )
        ledger.github_error = None
        ledger.start()
        try:
            async with asyncio.timeout(45):
                runtime = ProjectRuntime(
                    ledger,
                    clock,
                    tick_seconds=5,
                    action_attempts=1,
                    fixture_github_write=wire,
                )
                if first:
                    await seed(ledger, scope)
                    verdict = await ledger.merge_gate("clerk", scope.number)
                    require(
                        [reason.code for reason in verdict.reasons] == ["stale_ci"],
                        "synthetic gate did not authorize the stale path",
                    )
                    require(
                        await runtime.stage_branch_update(scope.number),
                        "failed to stage",
                    )
                await runtime.run_one_action()
                events = await store.events_after(0, 256)
                require(len(events) < 256, "unexpected fixture event volume")
                updates = [event for event in events if event.kind == BRANCH_UPDATED]
                require(
                    len(updates) <= 1
                    and all(
                        event.upstream_id == scope.key
                        and event.fields.get("repository") == REPO
                        and event.fields.get("number") == scope.number
                        and event.fields.get("head_sha") == scope.head
                        and event.fields.get("main_sha") == scope.base
                        for event in updates
                    ),
                    "unexpected branch update event",
                )
                items = (await ledger.read_board("orchestrator"))[1]
                return Turn(
                    len(updates),
                    await ledger.pending_action() is not None,
                    any(item.kind == BRANCH_UPDATE_RECONCILIATION for item in items),
                )
        finally:
            await ledger.stop()
            await store.close()
