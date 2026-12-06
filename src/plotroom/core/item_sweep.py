"""Reconcile recurring reminders and close settled items on each tick.

An acknowledgeable item stays until someone acknowledges it. Where the daemon can tell for itself
that nothing is left to look at, because an earlier version opened it or its subject has moved on,
it closes the item instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from plotroom.core.checklist_reminders import reconcile_checklist_reminders
from plotroom.core.merge_flakes import retire_flake_candidates
from plotroom.core.merge_notices import retire_merge_notices
from plotroom.core.outside_merge import retire_clean_outside_merges

if TYPE_CHECKING:
    from plotroom.core.merge_gate import GatePolicy
    from plotroom.core.unit_of_work import UnitOfWork


async def sweep_settled_items(
    uow: UnitOfWork,
    *,
    repository: str | None,
    policy: GatePolicy,
    workers: frozenset[str] = frozenset(),
) -> None:
    await reconcile_checklist_reminders(uow, workers)
    await retire_flake_candidates(uow, policy.ignore_checks)
    await retire_merge_notices(uow)
    if repository is not None and not policy.controller_merges:
        await retire_clean_outside_merges(uow, repository, policy)
