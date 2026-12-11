---
id: 73
type: bug
title: "A checklist reminder keeps its previous recipient after the owner becomes a configured worker"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "468"
remote: "https://github.com/mgd43b/plotroom/issues/468"
tracker_status: backlog
---

# A checklist reminder keeps its previous recipient after the owner becomes a configured worker

## Description

A checklist reminder for an owner who is not a configured worker goes to the orchestrator. If the owner is then configured as a worker, the reminder stays with the orchestrator until the next daily publication, so the worker can miss it for up to a day.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Open a 24-hour checklist reminder for an owner absent from the worker configuration; the orchestrator receives it.
2. Restart over the same ledger with the owner configured as a worker and run a tick.

Actual: the worker's inbox is empty and the item still belongs to the orchestrator until the next publication.

Expected: the reminder moves to the worker on the next tick.

Reproduced on main `9a98895` in a ledger test: `[] == [('worker:claude', 'claude')]`.

## Cause Hypothesis

Reconciliation checks the publication interval, and skips the item, before it works out the recipient.

## Acceptance Criteria

1. **The reminder follows the owner**
   **Given** an open reminder held by the orchestrator whose owner is now a configured worker
   **When** a tick runs
   **Then** the reminder moves to that worker, and its 24-hour schedule is unchanged
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 2

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Checklist reminders keep the previous recipient after a configuration change"
- Reminder routing — docs/features.md, "A declared owner that matches a configured worker receives the item in that worker's inbox"
- Related — https://github.com/mgd43b/plotroom/issues/423

## Notes

- Open question: a snoozed reminder that changes recipient; settle it during the build.
- Code locations, for the builder: `src/plotroom/core/checklist_reminders.py`.
- Risk: low, because routing of one reminder.
