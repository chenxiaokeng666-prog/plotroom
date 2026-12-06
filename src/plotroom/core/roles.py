"""Roles (AD-8): who an input comes from. ``<role>:<request_id>`` is unambiguous because no role
contains more than one colon and a worker slug contains none."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from plotroom.core.budgets import Budget
    from plotroom.core.events import Event
    from plotroom.core.lane_binding import SessionScope
    from plotroom.core.lanes import Lane
    from plotroom.core.next_items import Item

OBSERVER = "observer"
SIMPLE_TOKEN_ROLES = frozenset({"orchestrator", "clerk", "drain", "bridge", OBSERVER})
SIMPLE_ROLES = SIMPLE_TOKEN_ROLES | {"system"}
WORKER_FAMILY = "worker"
ROLE_FAMILIES = SIMPLE_ROLES | {WORKER_FAMILY}
_WORKER = re.compile(r"worker:([a-z0-9](?:[a-z0-9_-]*[a-z0-9])?)")


@dataclass(frozen=True)
class Identity:
    project_id: str
    role: str
    binding: str | None = None  # a working-directory prefix the token is limited to, when bound


def within_binding(binding: str, reported: str | None) -> bool:
    """Whether the directory a client reported lies inside the token's binding.

    The two are compared by path components after resolving symlinks, so ``/a/b`` admits
    ``/a/b/c`` and not ``/a/bc``. No report, a relative path or one that cannot be resolved is
    outside every binding. The client reports its own directory: this guards against mistakes.
    """
    if not reported:
        return False
    try:
        directory = Path(reported)
        if not directory.is_absolute():
            return False
        root = Path(binding).resolve().parts
        return directory.resolve().parts[: len(root)] == root
    except OSError, ValueError, RuntimeError:
        return False


def role_family(role: str) -> str:
    """The role family a registry names: ``worker:<slug>`` is ``worker``, the rest are themselves.

    Raises ``ValueError`` for anything outside the role grammar.
    """
    if role in SIMPLE_ROLES:
        return role
    if _WORKER.fullmatch(role):
        return WORKER_FAMILY
    raise ValueError(
        f"invalid role {role!r}: expected one of {sorted(SIMPLE_ROLES)} or worker:<slug>"
    )


def validate_token_role(role: str) -> None:
    """Validate a role that can be issued a credential."""
    if role_family(role) == "system":
        raise ValueError("system is an internal role and cannot have a token")


def board_read_role(role: str) -> str:
    """An observer sees the same committed board as the orchestrator."""
    return "orchestrator" if role == OBSERVER else role


@dataclass(frozen=True, slots=True)
class OwnershipView:
    """The calling role and read access to events in the command's transaction. ``scope``, when
    set, narrows the call to the lane the caller's session is bound to."""

    role: str
    _lookup: Callable[[str, str, str], Awaitable[Event | None]] = field(repr=False)

    _item: Callable[[str], Awaitable[Item | None]] = field(repr=False)

    _lane: Callable[[str], Awaitable[Lane | None]] = field(repr=False)

    _budget: Callable[[str], Awaitable[Budget | None]] = field(repr=False)

    scope: SessionScope | None = None

    async def find_lane(self, lane_id: str) -> Lane | None:
        return await self._lane(lane_id)

    async def find_event(self, source: str, kind: str, upstream_id: str) -> Event | None:
        return await self._lookup(source, kind, upstream_id)

    async def find_item(self, item_id: str) -> Item | None:
        return await self._item(item_id)

    async def find_budget(self, run: str) -> Budget | None:
        return await self._budget(run)


type Ownership = Callable[[OwnershipView, dict[str, Any]], Awaitable[bool]]


@dataclass(frozen=True)
class WriterRule:
    """A role family allowed to write, optionally subject to a read-only ownership predicate."""

    family: str
    owns: Ownership | None = None

    def __post_init__(self) -> None:
        if self.family == OBSERVER:
            raise ValueError("observer is a read-only role")
        if self.family not in ROLE_FAMILIES:
            raise ValueError(f"unknown writer role family {self.family!r}")


class WriterRules:
    """Authorization rows for command names and fully qualified event kinds."""

    def __init__(self) -> None:
        self._rules: dict[str, dict[str, WriterRule]] = {}

    def declare(self, operation: str, rules: tuple[WriterRule, ...]) -> None:
        if operation in self._rules:
            raise ValueError(f"writer rules for {operation!r} are already declared")
        by_family = {rule.family: rule for rule in rules}
        if len(by_family) != len(rules):
            raise ValueError(f"writer rules for {operation!r} declare a role family twice")
        self._rules[operation] = by_family

    def rule_for(self, operation: str, family: str) -> WriterRule | None:
        return self._rules.get(operation, {}).get(family)
