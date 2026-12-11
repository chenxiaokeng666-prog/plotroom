"""Per-project ticks and post-commit action dispatch."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import timedelta

from plotroom.core.actions import (
    BRANCH_UPDATE,
    CONTROLLER_MERGE,
    SWITCHBOARD_SEND,
    Action,
    finish_action,
    record_attempt,
)
from plotroom.core.branch_updates import (
    BRANCH_UPDATE_DECLINED,
    BranchUpdate,
    authorize_branch_update,
    complete_branch_update,
    eligible_branch_update,
    flag_branch_update_reconciliation,
    previous_branch_update,
    receipt_matches,
    stage_branch_update,
)
from plotroom.core.budgets import BUDGET_ITEM, record_budget_observations
from plotroom.core.events import Event, NewEvent, format_time
from plotroom.core.item_sweep import sweep_settled_items
from plotroom.core.lanes import holds_lane
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_READY
from plotroom.core.merge_gate import (
    GateSnapshot,
    authorized_label,
    determine_main_verdict,
    evaluate_gate,
    load_gate_snapshot,
)
from plotroom.core.outbox import OutboxMessage
from plotroom.core.trigger_actions import (
    MARK,
    NOTIFY,
    PROPOSE_ARCHIVE,
    SEND,
    DeliveryRoute,
    apply_local_action,
)
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.core.work_items import refresh_idle_workers
from plotroom.ports.clock import Clock
from plotroom.ports.github_write import FixtureGitHubMerge, FixtureGitHubWrite
from plotroom.ports.usage_meter import UsageMeter
from plotroom.ports.work_items import WorkItem, WorkItemSource

type ActionHandler = Callable[[Action], Awaitable[None]]
log = logging.getLogger("plotroom.runtime")


class _BranchUpdateDeferred(Exception):
    """Roll back a no-op without waking the action runner again."""


class _FixtureMergeDeferred(Exception):
    """Keep an unready action queued without spinning on a no-op transaction."""


class _SendRouteDeferred(Exception):
    """Keep a cap stop pending until its live lane has a delivery channel."""


def _input_name(read: Callable[[], Awaitable[None]]) -> str:
    """A readable name for an input in the log: its function, unwrapping ``partial``."""
    target = getattr(read, "func", read)
    return getattr(target, "__qualname__", type(target).__name__)


class ProjectRuntime:
    def __init__(
        self,
        ledger: Ledger,
        clock: Clock,
        *,
        tick_seconds: int,
        action_attempts: int,
        handlers: Mapping[str, ActionHandler] | None = None,
        delivery_routes: Mapping[str, DeliveryRoute] | None = None,
        workers: frozenset[str] = frozenset(),
        work_items: WorkItemSource | None = None,
        inputs: tuple[Callable[[], Awaitable[None]], ...] = (),
        fixture_github_write: FixtureGitHubWrite | None = None,
        fixture_github_merge: FixtureGitHubMerge | None = None,
        usage_meter: UsageMeter | None = None,
        switchboard_bridged: bool = False,
        retry_seconds: float = 5.0,
    ) -> None:
        self.ledger = ledger
        self.clock = clock
        self.interval = timedelta(seconds=tick_seconds)
        self.next_tick = clock.now() + self.interval
        self.action_attempts = action_attempts
        self.handlers: Mapping[str, ActionHandler] = handlers if handlers is not None else {}
        self.delivery_routes = dict(delivery_routes or {})
        self.workers = workers
        self.work_items = work_items
        self.usage_meter = usage_meter
        self.inputs = inputs
        self._bridge_workers = (
            tuple(
                worker
                for worker, route in self.delivery_routes.items()
                if route.channel == "switchboard"
            )
            if switchboard_bridged
            else None
        )
        self.fixture_github_write = fixture_github_write
        self._fixture_github_merge = (
            fixture_github_merge if ledger.merge_gate_policy.controller_merges is True else None
        )
        self._action_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task[None]] = []
        self._retry_seconds = retry_seconds
        self._sleep: Callable[[float], Awaitable[None]] = asyncio.sleep  # tests watch the backoff

    async def tick_if_due(self) -> bool:
        now = self.clock.now()
        if now < self.next_tick:
            return False
        scheduled_at = format_time(self.next_tick)
        items: tuple[WorkItem, ...] | None = ()
        if self.work_items is not None:
            try:
                items = await self.work_items.ready_items()
            except (OSError, ValueError, TimeoutError) as exc:
                items = None  # keep the last committed mirror if the source is unavailable
                log.warning(
                    "could not refresh the project ticket tree",
                    extra={"project": self.ledger.project_id, "reason": str(exc)},
                )

        readings = ()
        if self.usage_meter is not None:
            try:
                async with asyncio.timeout(self.interval.total_seconds()):
                    readings = await self.usage_meter.observations()
            except OSError, ValueError, TimeoutError:
                log.warning("could not read usage meter", extra={"project": self.ledger.project_id})

        async def tick(uow: UnitOfWork) -> None:
            if not (await uow.append(NewEvent("core", "core.tick", scheduled_at))).created:
                return
            if items is not None:
                await uow.replace_work_items(items)
            await record_budget_observations(uow, readings)
            await uow.retire_stale_outbox()
            await refresh_idle_workers(uow, self.workers)
            await self.ledger.watchers.reconcile(uow)
            await sweep_settled_items(
                uow,
                repository=self.ledger.github_repository,
                policy=self.ledger.merge_gate_policy,
                workers=self.workers,
            )
            uow.all_merge_pulls = True

        await self.ledger.run("system", tick)
        # Keep the cadence after delays without replaying a burst of stale ticks.
        finished = max(now, self.clock.now())
        self.next_tick += ((finished - self.next_tick) // self.interval + 1) * self.interval
        return True

    async def run_one_action(self) -> bool:
        async with self._action_lock:
            after = 0
            while True:
                page = await self.ledger.pending_actions(
                    after=after,
                    skip_branch_updates=self.fixture_github_write is None,
                    skip_controller_merges=self._fixture_github_merge is None,
                    skip_bridge_workers=self._bridge_workers,
                )
                if not page:
                    return False
                for entry in page:
                    if await self._run_action(entry.action):
                        return True
                after = page[-1].position

    async def _run_action(self, action: Action) -> bool:
        pinned = action.kind in (BRANCH_UPDATE, CONTROLLER_MERGE)
        if action.attempts >= self.action_attempts and not pinned:
            await self.ledger.run("system", lambda uow: finish_action(uow, action, "failed"))
            return True
        failed = False
        try:
            if await self._dispatch(action):
                return True
        except _BranchUpdateDeferred, _FixtureMergeDeferred, _SendRouteDeferred:
            return False
        except Exception:
            if action.kind == BRANCH_UPDATE:
                log.warning("fixture branch update dispatch was deferred")
                return False
            # Action payloads and exception text may be sensitive. The item points to the key.
            log.warning("action attempt failed", extra={"kind": action.kind})
            failed = True

        async def commit_attempt(uow: UnitOfWork) -> None:
            completed = await record_attempt(uow, action)
            if not failed:
                await finish_action(uow, completed, "done")
            # A fixture response may have been lost on the last allowed attempt.
            elif completed.attempts >= self.action_attempts and (
                not pinned or action.attempts >= self.action_attempts
            ):
                await finish_action(uow, completed, "failed")

        await self.ledger.run("system", commit_attempt)
        return True

    def _eligible_update(self, uow: UnitOfWork, snapshot: GateSnapshot) -> BranchUpdate | None:
        if self.ledger.github_error is not None:
            return None
        return eligible_branch_update(snapshot, self.ledger.merge_gate_policy, uow.now())

    async def stage_branch_update(self, number: int) -> bool:
        """Queue an eligible action using the same snapshot and policy as the dry gate."""
        if self.fixture_github_write is None:
            return False

        async def stage(uow: UnitOfWork) -> bool:
            snapshot = await load_gate_snapshot(uow, self.ledger.github_repository, number)
            update = self._eligible_update(uow, snapshot)
            return update is not None and await stage_branch_update(uow, update)

        return await self.ledger.run("system", stage)

    async def _dispatch_branch_update(self, action: Action) -> None:
        port = self.fixture_github_write
        repository = action.payload["repository"]
        number = action.payload["number"]
        head_sha = action.payload["head_sha"]
        branch = action.payload.get("branch")
        if (
            port is None
            or repository != self.ledger.github_repository
            or action.key != f"{BRANCH_UPDATE}:{number}:{head_sha}"
        ):
            raise _BranchUpdateDeferred

        def allowed(update: BranchUpdate | None) -> bool:
            return update is not None and update.key == action.key and update.branch == branch

        async def prepare(uow: UnitOfWork) -> tuple[Action, Event] | None:
            snapshot = await load_gate_snapshot(uow, repository, number)
            if action.payload.get("bound_receipt") is not True:
                if snapshot.freeze_reason is not None:
                    raise _BranchUpdateDeferred
                await finish_action(
                    uow, action, "failed", failure_reason="legacy unbound branch update"
                )
                return None
            prior = await previous_branch_update(uow, action)
            if action.attempts and prior is None:
                log.warning("fixture branch update authorization is unavailable")
                raise _BranchUpdateDeferred
            declined = (
                await uow.find_event("core", BRANCH_UPDATE_DECLINED, prior.upstream_id)
                if prior is not None
                else None
            )
            outstanding = prior if declined is None else None

            async def defer() -> None:
                if outstanding is None or not await flag_branch_update_reconciliation(
                    uow, outstanding
                ):
                    raise _BranchUpdateDeferred

            if snapshot.freeze_reason is not None:
                await defer()
                return None
            update = self._eligible_update(uow, snapshot)
            if outstanding is None and update is not None and allowed(update):
                calls_before = (
                    prior.fields["calls_before"] + int(declined.fields["sent"])
                    if prior is not None and declined is not None
                    else 0
                )
                if calls_before >= self.action_attempts:
                    await finish_action(uow, action, "failed")
                    return None
                result = await authorize_branch_update(
                    uow,
                    action,
                    update,
                    calls_before=calls_before,
                    after_unsent=declined is not None and not declined.fields["sent"],
                )
                if result is not None:
                    return result
                raise _BranchUpdateDeferred

            try:
                receipt = await port.update_branch(
                    repository=repository,
                    number=number,
                    action_key=action.key,
                    expected_head_sha=head_sha,
                    expected_main_sha=None,
                    recovery_only=True,
                )
            except Exception:
                log.warning("fixture branch update receipt lookup failed")
                await defer()
                return None
            if receipt is not None:
                if outstanding is not None and receipt_matches(receipt, outstanding):
                    await complete_branch_update(uow, action, receipt, branch, outstanding)
                    return None
                log.warning("fixture branch update receipt did not match its authorization")
            elif outstanding is None:
                pull = snapshot.pull
                if pull is not None and pull.complete and pull.state == "merged":
                    await finish_action(uow, action, "done")
                    return None
            await defer()
            return None

        prepared = await self.ledger.run("system", prepare)
        if prepared is None:
            return
        attempted, authorization = prepared

        async def submit(uow: UnitOfWork) -> None:
            snapshot = await load_gate_snapshot(uow, repository, number)
            update = self._eligible_update(uow, snapshot)
            main_sha = authorization.fields["main_sha"]
            if update is None or not allowed(update) or update.main_sha != main_sha:
                # The gate moved between commits. This turn has sent nothing.
                await uow.append(
                    NewEvent(
                        "core", BRANCH_UPDATE_DECLINED, authorization.upstream_id, {"sent": False}
                    )
                )
                return
            try:
                receipt = await port.update_branch(
                    repository=repository,
                    number=number,
                    action_key=action.key,
                    expected_head_sha=head_sha,
                    expected_main_sha=main_sha,
                    recovery_only=False,
                )
            except Exception:
                log.warning("fixture branch update outcome is unknown; receipt required")
                await flag_branch_update_reconciliation(uow, authorization)
                return
            if receipt is None:
                await uow.append(
                    NewEvent(
                        "core", BRANCH_UPDATE_DECLINED, authorization.upstream_id, {"sent": True}
                    )
                )
            elif receipt_matches(receipt, authorization):
                await complete_branch_update(uow, attempted, receipt, branch, authorization)
            else:
                log.warning("fixture branch update receipt did not match its authorization")
                await flag_branch_update_reconciliation(uow, authorization)

        await self.ledger.run("system", submit)

    async def _dispatch_fixture_merge(self, action: Action) -> None:
        port = self._fixture_github_merge
        policy = self.ledger.merge_gate_policy
        repository, number = action.payload["repository"], action.payload["number"]
        head, main = action.payload["head_sha"], action.payload["main_sha"]
        method = action.payload["method"]
        effect_key = action.payload["effect_key"]
        if port is None or repository != self.ledger.github_repository:
            raise _FixtureMergeDeferred

        async def dispatch(uow: UnitOfWork) -> None:
            local = self.ledger.gate_availability(await load_gate_snapshot(uow, repository, number))
            evidence = await port.merge_evidence(
                repository=repository,
                number=number,
                action_key=effect_key,
            )
            if evidence.applied is True:
                await finish_action(uow, action, "done")
                return

            pull = local.pull
            if pull is None or pull.state != "open" or pull.head_sha != head:
                await finish_action(uow, action, "done")
                return
            item = await uow.active_item(MERGE_READY, str(number))
            if (
                item is None
                or item.id != action.payload["item_id"]
                or method != policy.merge_method
            ):
                await finish_action(uow, action, "done")
                return
            now = uow.now()
            actual = evidence.snapshot
            if (
                self.ledger.github_error is not None
                or item.state != "open"
                or (item.context["head_sha"], item.context["main_sha"]) != (head, main)
                or actual is None
                or not evidence.revision
                or actual.pull is None
                or (actual.pull.repository, actual.pull.number) != (repository, number)
            ):
                raise _FixtureMergeDeferred

            for snapshot in (local, actual):
                if (
                    evaluate_gate(
                        snapshot,
                        policy,
                        now,
                        expected_head_sha=head,
                        expected_main_sha=main,
                    ).verdict
                    != "MERGE"
                    or determine_main_verdict(snapshot, policy, now).kind != "green"
                    or authorized_label(snapshot, policy, now, policy.fix_label) is not None
                ):
                    raise _FixtureMergeDeferred

            if action.attempts >= self.action_attempts:
                await finish_action(uow, action, "failed")
                return
            if not await port.merge(
                repository=repository,
                number=number,
                action_key=effect_key,
                expected_head_sha=head,
                expected_main_sha=main,
                method=policy.merge_method,
                evidence_revision=evidence.revision,
            ):
                raise _FixtureMergeDeferred
            await finish_action(uow, await record_attempt(uow, action), "done")

        await self.ledger.run("system", dispatch)

    async def _dispatch(self, action: Action) -> bool:
        """Dispatch the effect. Local effects record their attempt in the same commit."""
        if action.kind == BRANCH_UPDATE:
            await self._dispatch_branch_update(action)
            return True
        if action.kind == CONTROLLER_MERGE:
            await self._dispatch_fixture_merge(action)
            return True
        if action.kind == SEND:
            worker = action.payload["worker"]
            pinned_lane = (
                action.payload["lane"] if action.key.startswith(f"{BUDGET_ITEM.name}:") else None
            )
            route = self.delivery_routes.get(worker)
            if pinned_lane is not None and (route is None or route.channel == "switchboard"):

                async def check_lane(uow: UnitOfWork) -> bool:
                    current = await holds_lane(uow, worker, pinned_lane)
                    if current and route is None:
                        # Roll back the read so the action runner does not wake itself to retry.
                        raise _SendRouteDeferred
                    return current

                if not await self.ledger.run("system", check_lane):
                    return False
            if route is None:
                raise KeyError(worker)
            if route.channel == "switchboard":
                payload = {"to": route.destination, "body": action.payload["text"]}
                if pinned_lane is not None:
                    payload.update(worker=worker, lane=pinned_lane)
                await self.handlers[SWITCHBOARD_SEND](
                    replace(action, kind=SWITCHBOARD_SEND, payload=payload)
                )
                return False

            async def stage(uow: UnitOfWork) -> None:
                if pinned_lane is not None and not await holds_lane(uow, worker, pinned_lane):
                    return
                await uow.insert_outbox(
                    OutboxMessage(
                        action.key,
                        worker,
                        route.destination,
                        action.payload["text"],
                        await uow.allocate_seq(),
                    )
                )

            await self._commit_local(action, stage)
            return True
        if action.kind in (NOTIFY, MARK, PROPOSE_ARCHIVE):

            async def apply(uow: UnitOfWork) -> None:
                await apply_local_action(uow, action, self.ledger.github_repository)

            await self._commit_local(action, apply)
            return True
        await self.handlers[action.kind](action)
        return False

    async def _commit_local(
        self, action: Action, apply: Callable[[UnitOfWork], Awaitable[None]]
    ) -> None:
        async def commit(uow: UnitOfWork) -> None:
            attempted = await record_attempt(uow, action)
            await apply(uow)
            await finish_action(uow, attempted, "done")

        await self.ledger.run("system", commit)

    def start(self) -> None:
        self._tasks = [asyncio.create_task(self._ticks()), asyncio.create_task(self._actions())]
        self._tasks.extend(
            asyncio.ensure_future(self._supervised(f"input {_input_name(read)}", read))
            for read in self.inputs
        )

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        results = await asyncio.gather(*self._tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                log.error("project background task failed", exc_info=result)
        self._tasks.clear()

    async def _ticks(self) -> None:
        async def ticks() -> None:
            while True:
                await asyncio.sleep(max(0, (self.next_tick - self.clock.now()).total_seconds()))
                await self.tick_if_due()

        await self._supervised("tick", ticks)

    async def _actions(self) -> None:
        async def actions() -> None:
            while True:
                committed = self.ledger.commit_signal
                if not await self.run_one_action():
                    await committed.wait()

        await self._supervised("action", actions)

    async def _supervised(self, loop: str, run: Callable[[], Awaitable[None]]) -> None:
        """Run a background loop for the daemon's life: restart it after a failure.

        A transient fault (SQLite busy past its timeout, a provider read) must not end the loop
        while the project still reports ready. A failed tick leaves ``next_tick`` where it was,
        so the restarted loop runs that tick at once. The delay doubles while the loop keeps
        failing, up to a minute, and resets once it has run for a whole delay.
        """
        delay = self._retry_seconds
        while True:
            started = asyncio.get_running_loop().time()
            try:
                await run()
                return
            except Exception as exc:
                if asyncio.get_running_loop().time() - started > max(delay, 1.0):
                    delay = self._retry_seconds  # it ran healthy for a while: start over
                # Exception text can carry provider data; the class is enough to find the line.
                log.error(
                    "project background loop failed; restarting it",
                    extra={
                        "project": self.ledger.project_id,
                        "loop": loop,
                        "error": type(exc).__name__,
                        "retry_seconds": delay,
                    },
                )
            await self._sleep(delay)
            delay = min(max(delay * 2, self._retry_seconds), 60.0)
