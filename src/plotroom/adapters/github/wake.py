"""Transient wake-up hints from signed webhook deliveries, coalesced and bounded per project.

A delivery never carries a GitHub fact into the projection: it only names what the project's own
poller should read next. Each project has one ``WakeQueue``. The receiver offers it the targets a
delivery names; the poller takes them in batches between its scheduled cycles and runs the reads
under a ``ForcedAllowance``, which every GitHub request of that work passes first.

Everything here is in memory. A restart loses pending hints and the delivery-ID cache, and the
interval poll covers whatever they would have woken.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass

from plotroom.adapters.github.budget import RateBudget
from plotroom.core.github import ReadInterrupted

WINDOW_SECONDS = 1.0  # one fixed window from the first eligible delivery
MAX_PENDING = 64  # targets waiting per project
MAX_DELIVERY_IDS = 4096  # recent delivery IDs kept per project
DELIVERY_ID_SECONDS = 24 * 3600
ROLLING_SECONDS = 60.0
MAX_STARTS = 6  # forced polls per project per rolling minute
MAX_REQUESTS = 30  # GitHub requests of forced work per project per rolling minute

# Target kinds: what a forced poll reads.
PULL = "pull"  # key: PR number
REVIEWS = "reviews"  # key: PR number
CHECKS = "checks"  # key: head SHA
STATUS = "status"  # key: head SHA
MAIN = "main"
ISSUES = "issues"
DEPLOYMENT = "deployment"  # key: deployment ID
REPOSITORY = "repository"

# What ``offer`` did with a delivery.
QUEUED = "queued"
ABSORBED = "absorbed"
DUPLICATE = "duplicate"
DROPPED = "dropped"
IGNORED = "ignored"


@dataclass(frozen=True, order=True)
class WakeTarget:
    kind: str
    key: str = ""


REPOSITORY_WIDE = WakeTarget(REPOSITORY)


@dataclass
class WakeCounters:
    """What the receiver and the pollers it wakes have done since the process started."""

    received: int = 0
    verified: int = 0
    rejected: int = 0
    forced_polls_started: int = 0
    absorbed: int = 0

    def render(self) -> dict[str, int]:
        return asdict(self)


class ForcedReadStopped(ReadInterrupted):
    """Forced work reached a stop before a request: its cap, the rate floor, a cooldown or the
    deadline.

    Outside every read-error tuple, so the resource being read when it is raised records
    nothing, and the forced poll ends at its top.
    """


class WakeQueue:
    """One project's pending targets, recent delivery IDs and rolling forced-work caps."""

    def __init__(
        self,
        counters: WakeCounters | None = None,
        *,
        now: Callable[[], float] = time.monotonic,
        window: float = WINDOW_SECONDS,
    ) -> None:
        self.counters = counters if counters is not None else WakeCounters()
        self.now = now
        self._window = window
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._open: dict[WakeTarget, None] = {}  # the window still collecting
        self._closes_at: float | None = None
        self._ready: dict[WakeTarget, None] = {}  # closed windows no poll has started
        self._starts: deque[float] = deque()
        self._requests: deque[float] = deque()
        self.changed = asyncio.Event()
        # Deliveries that asked for the repository-wide cycle, counted so a cycle clears only the
        # ones that came before it started; None when none was pending at the cycle's start.
        self._repository_offers = 0
        self._repository_at_cycle: int | None = None
        # The default branch the projection records, refreshed by the poller after each pass, so
        # a push can be classified without a store read.
        self.default_branch: str | None = None

    @property
    def pending(self) -> int:
        return len(self._open) + len(self._ready)

    def offer(self, delivery_id: str, targets: Iterable[WakeTarget]) -> str:
        """Check and record a delivery, and schedule its targets, in one synchronous step."""
        wanted = list(dict.fromkeys(targets))
        if not wanted:
            return IGNORED
        now = self.now()
        self._forget(now)
        if delivery_id in self._seen:
            return DUPLICATE
        fresh = [t for t in wanted if t not in self._open and t not in self._ready]
        if self.pending + len(fresh) > MAX_PENDING:
            return DROPPED  # not recorded: a redelivery may find room
        self._seen[delivery_id] = now
        while len(self._seen) > MAX_DELIVERY_IDS:
            self._seen.popitem(last=False)
        self.counters.absorbed += len(wanted) - len(fresh)
        if REPOSITORY_WIDE in wanted:
            self._repository_offers += 1
        if not fresh:
            return ABSORBED
        if self._closes_at is None:
            self._closes_at = now + self._window
        self._open.update(dict.fromkeys(fresh))
        self.changed.set()
        return QUEUED

    def cycle_started(self) -> None:
        """A scheduled cycle is starting: note whether a repository-wide target is pending."""
        pending = REPOSITORY_WIDE in self._open or REPOSITORY_WIDE in self._ready
        self._repository_at_cycle = self._repository_offers if pending else None

    def cycle_covered(self) -> None:
        """The cycle committed and ran its detail pass: it covers the repository-wide target that
        was pending when it started, unless another delivery asked for it during the cycle, which
        may have read past that change: then the target stays for a woken poll."""
        seen, self._repository_at_cycle = self._repository_at_cycle, None
        if seen is None or seen != self._repository_offers:
            return
        absorbed = False
        for pending in (self._open, self._ready):
            if pending.pop(REPOSITORY_WIDE, False) is None:
                absorbed = True
        if absorbed:
            self.counters.absorbed += 1
        if not self._open:
            self._closes_at = None

    def take(self) -> frozenset[WakeTarget] | None:
        """The ready batch, when a start and at least one request remain in the rolling minute."""
        now = self.now()
        self._close(now)
        if not self._ready:
            return None
        self._trim(now)
        if len(self._starts) >= MAX_STARTS or len(self._requests) >= MAX_REQUESTS:
            return None
        batch = frozenset(self._ready)
        self._ready.clear()
        return batch

    def record_start(self) -> None:
        """A forced poll started (after its cooldown check)."""
        self._starts.append(self.now())
        self.counters.forced_polls_started += 1

    def admit_request(self) -> bool:
        """Count one forced request, or say the rolling minute has none left."""
        now = self.now()
        self._trim(now)
        if len(self._requests) >= MAX_REQUESTS:
            return False
        self._requests.append(now)
        return True

    def next_time(self) -> float | None:
        """When the queue next needs attention: its window closes, or a capped batch may start."""
        now = self.now()
        times: list[float] = []
        if self._closes_at is not None:
            times.append(self._closes_at)
        if self._ready:
            self._trim(now)
            blocked = [
                window[0] + ROLLING_SECONDS
                for window, cap in ((self._starts, MAX_STARTS), (self._requests, MAX_REQUESTS))
                if len(window) >= cap
            ]
            times.append(max(blocked) if blocked else now)
        return min(times) if times else None

    def _close(self, now: float) -> None:
        if self._closes_at is not None and now >= self._closes_at:
            self._ready.update(self._open)
            self._open.clear()
            self._closes_at = None

    def _trim(self, now: float) -> None:
        for window in (self._starts, self._requests):
            while window and window[0] <= now - ROLLING_SECONDS:
                window.popleft()

    def _forget(self, now: float) -> None:
        while self._seen and next(iter(self._seen.values())) <= now - DELIVERY_ID_SECONDS:
            self._seen.popitem(last=False)


class ForcedAllowance:
    """What one forced poll may still spend. ``RateBudget.admit`` asks it before every request."""

    def __init__(self, queue: WakeQueue, budget: RateBudget | None, deadline: float) -> None:
        self._queue = queue
        self._budget = budget
        self._deadline = deadline

    def admit(self) -> None:
        if self._queue.now() >= self._deadline:
            raise ForcedReadStopped("the interval poll is due")
        if self._budget is not None and self._budget.holding():
            raise ForcedReadStopped("the GitHub rate floor is reached")
        if self._budget is not None and self._budget.cooling():
            raise ForcedReadStopped("a GitHub cooldown is running")
        if not self._queue.admit_request():
            raise ForcedReadStopped("the forced-request cap is reached")
