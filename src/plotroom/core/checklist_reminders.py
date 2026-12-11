"""Publish durable reminders for open post-merge work."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

from plotroom.core.checklists import CHECKLIST_REMINDER, ReminderStep
from plotroom.core.events import format_time
from plotroom.core.next_items import ItemKind

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork

REMINDER_INTERVAL = timedelta(hours=24)
CHECKLIST_REMINDER_ITEM = ItemKind(
    CHECKLIST_REMINDER, 10, True, ("Complete the listed post-merge steps",)
)


async def reconcile_checklist_reminders(uow: UnitOfWork, workers: frozenset[str]) -> None:
    now = uow.now()
    cutoff = format_time(now - REMINDER_INTERVAL)
    groups: dict[tuple[str, str], list[ReminderStep]] = defaultdict(list)
    for step in await uow.reminder_steps(cutoff):
        groups[step.lane, step.owner].append(step)

    active = {item.subject_ref: item for item in await uow.active_items(CHECKLIST_REMINDER)}
    for (lane, owner), steps in groups.items():
        subject = json.dumps((lane, owner), separators=(",", ":"))
        item = active.pop(subject, None)
        payload = [step.render() for step in steps]
        role = f"worker:{owner}" if owner in workers else "orchestrator"
        if item is not None and item.context["published_at"] > cutoff:
            if item.role != role:
                # The owner became (or stopped being) a configured worker: move the reminder now,
                # keeping its daily schedule, rather than at its next publication.
                await uow.clear_item(CHECKLIST_REMINDER, subject)
                await uow.raise_item(
                    CHECKLIST_REMINDER,
                    subject,
                    role,
                    {**item.context, "steps": payload},
                    state="snoozed" if item.state == "snoozed" else "open",
                )
            elif item.state == "open" and item.context["steps"] != payload:
                context = {**item.context, "steps": payload}
                await uow.save_item(replace(item, context=context), record_change=False)
            continue
        if item is not None and item.role != role:
            await uow.clear_item(CHECKLIST_REMINDER, subject)
        await uow.raise_item(
            CHECKLIST_REMINDER,
            subject,
            role,
            {
                "lane": lane,
                "owner": owner,
                "published_at": format_time(now),
                "steps": payload,
            },
        )
    for subject in sorted(active):
        await uow.clear_item(CHECKLIST_REMINDER, subject)
