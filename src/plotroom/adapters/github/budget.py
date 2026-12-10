"""What the poller has spent of GitHub's shared per-user limit, and the floor it keeps.

One ``RateBudget`` per project records the core-bucket headers of every response the pollers read
(the two read choke points call ``observe``) and counts the requests. It adds no cooldown of its
own: crossing the floor saves a ``RATE_FLOOR`` row beside the ``PULL_REQUESTS`` and ``DETAILS``
rows, and the existing cooldown reads honor it.
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx

from plotroom.core.events import format_time
from plotroom.core.github import RATE_FLOOR, FetchRetry
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_READY
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.ports.clock import Clock

log = logging.getLogger("plotroom.github")
OPTIONAL_MARGIN = 2  # optional reads stop at this many floors; whole cycles stop at one
CYCLE = "cycle"  # the scheduled poll; anything else is a caller asking for a read
_caller: ContextVar[str] = ContextVar("github_rate_caller", default=CYCLE)
RESERVE_DIVISOR = 4  # a hold's gate-only passes stop at this fraction of the floor


class Admission(Protocol):
    """What forced (webhook-woken) work may still spend; raises to stop it before a request."""

    def admit(self) -> None: ...


_admission: ContextVar[Admission | None] = ContextVar("github_forced_admission", default=None)


@dataclass(frozen=True)
class RateFloor:
    """The requests to leave for other clients: a count, or a share of the limit GitHub reports."""

    count: int | None = None
    share: float = 0.2

    @property
    def enabled(self) -> bool:
        return self.count != 0 and (self.count is not None or self.share > 0)

    def resolve(self, limit: int | None) -> int:
        """The floor in requests; 0 (no floor) when it is a share and no limit has been seen."""
        if self.count is not None:
            return self.count
        return round(self.share * limit) if limit else 0


class RateBudget:
    def __init__(self, clock: Clock, floor: RateFloor | None = None) -> None:
        self._clock = clock
        self.floor = floor or RateFloor()
        self.limit: int | None = None
        self.remaining: int | None = None
        self.reset: datetime | None = None
        self.by_caller: dict[str, int] = {}  # requests since the last ``take_spend``
        self.cooling_until: datetime | None = None  # the latest cooldown a reader recorded

    def observe(self, response: httpx.Response) -> None:
        """Count one request and note the core bucket's headers (GraphQL has its own bucket)."""
        name = _caller.get()
        self.by_caller[name] = self.by_caller.get(name, 0) + 1
        if response.headers.get("X-RateLimit-Resource", "core") != "core":
            return
        try:
            remaining = int(response.headers["X-RateLimit-Remaining"])
            reset = datetime.fromtimestamp(int(response.headers["X-RateLimit-Reset"]), tz=UTC)
        except KeyError, ValueError, OverflowError, OSError:
            return
        self.remaining, self.reset = remaining, reset
        with suppress(KeyError, ValueError):
            self.limit = int(response.headers["X-RateLimit-Limit"])

    @property
    def requests(self) -> int:
        return sum(self.by_caller.values())

    @contextmanager
    def calling(self, name: str) -> Generator[None]:
        """Count the requests made inside as ``name``'s, not the scheduled cycle's."""
        token = _caller.set(name)
        try:
            yield
        finally:
            _caller.reset(token)

    @contextmanager
    def admitting(self, admission: Admission) -> Generator[None]:
        """Make every request inside ask ``admission`` first (``admit``)."""
        token = _admission.set(admission)
        try:
            yield
        finally:
            _admission.reset(token)

    def admit(self) -> None:
        """Called before every request: forced work stops here, before it spends anything."""
        admission = _admission.get()
        if admission is not None:
            admission.admit()

    def note_cooldown(self, until: datetime) -> None:
        """A reader recorded a cooldown until ``until``: forced work stops while it runs."""
        if self.cooling_until is None or until > self.cooling_until:
            self.cooling_until = until

    def cooling(self) -> bool:
        return self.cooling_until is not None and self._clock.now() < self.cooling_until

    def take_spend(self) -> dict[str, int]:
        spent, self.by_caller = self.by_caller, {}
        return spent

    def _below(self, scale: float) -> bool:
        floor = self.floor.resolve(self.limit)
        return (
            floor > 0
            and self.remaining is not None
            and self.reset is not None
            and self._clock.now() < self.reset
            and self.remaining < floor * scale
        )

    def optional_ok(self) -> bool:
        """Whether reads nothing needs right now (deployments, backfills, kept logs) may go on."""
        return not self._below(OPTIONAL_MARGIN)

    def holding(self) -> bool:
        """Whether whole cycles are deferred until the limit resets."""
        return self._below(1)

    def reserve_ok(self) -> bool:  # also what an essential read may still spend
        """Whether a hold may still spend on keeping a merge verdict fresh."""
        return not self._below(1 / RESERVE_DIVISOR)


async def hold_until(
    ledger: Ledger, repository: str, now: datetime, budget: RateBudget | None
) -> datetime | None:
    """The saved hold's end, when it still runs and the floor is still configured."""
    if budget is None or not budget.floor.enabled:
        return None  # a floor turned off since the hold was saved frees the poller
    row = await ledger.fetch_retry(repository, RATE_FLOOR)
    until = datetime.fromisoformat(row.until) if row else None
    return until if until is not None and until > now else None


async def enter_hold(ledger: Ledger, clock: Clock, repository: str, budget: RateBudget) -> bool:
    """Save the hold under the floor until the reset. True when it is new (and was logged)."""
    assert budget.reset is not None
    until = budget.reset + timedelta(seconds=1)
    known = await hold_until(ledger, repository, clock.now(), budget)
    if known is not None and known >= until:
        ledger.set_github_hold(format_time(known))
        return False
    # A hold has a known end: no backoff grows from it.
    row = FetchRetry(format_time(until), 60)
    await ledger.run("system", lambda uow: uow.save_fetch_retry(repository, RATE_FLOOR, row))
    ledger.set_github_hold(row.until)
    log.warning(
        "GitHub rate limit down to %s of %s, under the floor of %d: holding polling until %s "
        "(the limit resets then). Board reads serve the last state, with its age; the merge gate "
        "refuses evidence older than its window.",
        budget.remaining,
        budget.limit,
        budget.floor.resolve(budget.limit),
        row.until,
        extra={"project": ledger.project_id},
    )
    return True


async def merge_verdict_live(ledger: Ledger) -> frozenset[str]:
    """The pull requests a merge verdict is open for: the evidence a hold may keep fresh."""

    async def read(uow: UnitOfWork) -> frozenset[str]:
        return frozenset(await uow.active_item_subjects(MERGE_READY))

    return await ledger.run("system", read)
