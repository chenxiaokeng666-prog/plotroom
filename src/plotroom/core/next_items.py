"""Ranked, durable next items and their lifecycle (AD-18)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from plotroom.core.checklists import CHECKLIST_REMINDER
from plotroom.core.events import LedgerError
from plotroom.core.roles import OwnershipView

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork


@dataclass(frozen=True)
class ItemKind:
    name: str
    rank_class: int
    state_backed: bool
    suggested_actions: tuple[str, ...]
    acknowledgeable: bool = True


@dataclass(frozen=True)
class Item:
    id: str
    kind: str
    subject_ref: str
    dedup_key: str
    role: str
    rank_class: int
    state: Literal["open", "snoozed", "closed"]
    opened_seq: int
    closed_seq: int | None
    seq: int
    context: dict[str, Any]
    suggested_actions: tuple[str, ...]


def visible(item: Item, role: str) -> bool:
    return item.role == role or role == "orchestrator"


async def owns_ack(view: OwnershipView, args: dict[str, Any]) -> bool:
    """Whether the role sees the item. A scoped session bound to no lane acknowledges nothing,
    and a bound one nothing about a sibling lane of its worker.

    A worker's item names its lane as ``lane`` in its context (a merge refusal, a branch update
    conflict). One that names no open lane is the whole worker's. A checklist reminder can
    explicitly address a worker about a different worker's lane.
    """
    scope = view.scope
    if scope is not None and scope.lane is None:
        raise LedgerError("forbidden", scope.reason)
    item = await view.find_item(args["item"])
    if item is None or not visible(item, view.role):
        return False
    if scope is not None:
        named = item.context.get("lane")
        if isinstance(named, str) and named != scope.lane:
            lane = await view.find_lane(named)
            if lane is not None and lane.state != "archived":
                if item.kind == CHECKLIST_REMINDER and view.role != f"worker:{lane.worker}":
                    return True  # This worker was explicitly addressed about another worker's lane.
                raise LedgerError(
                    "forbidden", f"{scope.reason}, and the item is about another lane"
                )
    return True


async def ack(uow: UnitOfWork, args: dict[str, Any]) -> dict[str, Any]:
    item = await uow.find_item(args["item"])
    if item is None:
        raise LedgerError("not_found", "next item not found")
    if item.state != "open":
        return {"item": item.id, "state": item.state, "changed": False}
    kind = uow.item_kind(item.kind)
    if not kind.acknowledgeable:
        raise LedgerError("conflict", "this item requires reconciliation before it can be cleared")
    if kind.state_backed:
        updated = replace(item, state="snoozed", seq=await uow.allocate_seq())
    else:
        seq = await uow.allocate_seq()
        updated = replace(item, state="closed", seq=seq, closed_seq=seq)
    await uow.save_item(updated)
    return {"item": item.id, "state": updated.state, "changed": True}


async def ack_kind(uow: UnitOfWork, args: dict[str, Any]) -> dict[str, Any]:
    """Acknowledge every open item of one kind, each as ``ack`` would."""
    kind = uow.item_kind(args["kind"])
    if not kind.acknowledgeable:
        raise LedgerError("conflict", "this item requires reconciliation before it can be cleared")
    items: list[str] = []
    for subject in sorted(await uow.active_item_subjects(kind.name)):
        item = await uow.active_item(kind.name, subject)
        if item is not None and (await ack(uow, {"item": item.id}))["changed"]:
            items.append(item.id)
    return {"kind": kind.name, "acknowledged": len(items), "items": items}
