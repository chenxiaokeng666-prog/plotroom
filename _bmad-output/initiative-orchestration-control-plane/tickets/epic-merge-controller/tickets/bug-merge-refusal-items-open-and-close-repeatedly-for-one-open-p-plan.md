---
title: "merge_refusal items open and close repeatedly for one open PR (#277)"
type: bugfix
ticket: '23'
created: '2026-11-30'
status: ready-for-dev
baseline_revision: ''
route: full
route_source: auto
risk: low
review: ''
review_source: ''
lenses_ran: []
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** In the trial, `merge_refusal` items for one open PR opened and closed repeatedly as the merge controller re-evaluated it. The code shows two ways: `_refusal_item` closes the active item and opens a new one (new id, two change rows) whenever the item's context differs, though `raise_item` can update a state-backed item in place; and the item is cleared whenever a refusal turns quiet or transient (for example `checks_unreadable` while the checks resource is momentarily absent), then opened again when the reason returns. The cause in the trial is not proven.

**Approach:** First write tests that reproduce the repeated open/close, one per mechanism above, and watch them fail. Then make the item persistent while the refusal holds: update it in place when the reason changes for the same owner, and close it only when the PR is no longer refused or no longer eligible, or when its owner changes.

## Boundaries & Constraints

**Always:** One open `merge_refusal` item per open PR while a refusal reason holds. A changed reason for the same owner keeps the item id and updates its context. A changed owner (lane worker or orchestrator) closes and reopens, because the item is addressed to that role. Keep one `core.merge_refusal_reported` and one `core.merge_refusal_delivered` event per head, reason and recipient, as today. Quiet reasons (`checks_pending`, `checks_below_minimum`) keep clearing the item, since the refusal is no longer actionable.

**Never:** Change the gate's verdicts or reason codes. Change which PRs are gated (draft, skip label, not open). Keep an item open after a MERGE verdict, a merge, a close, or a draft or skip-label change.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Reason holds | Same refusal over several controller evaluations of one open PR | One item, same id, opened once; no close and no extra change rows | None |
| Reason changes | Same owner, code or detail changes | Same item id, context updated, state open at every point; one new reported and delivered event pair for the new reason | None |
| Owner changes | Lane worker becomes the orchestrator (lane archived) | Old item closed, new item opened for the new owner | None |
| Quiet reason | Refusal becomes `checks_pending` | Item closes; reopens when an actionable reason returns | None |
| Transient evidence gap | The gate answers `checks_unreadable` or `pr_unavailable` because evidence is momentarily missing while the refusal item is open | Item stays open with its prior reason until the gate gives a clear verdict (MERGE, quiet, or ineligible); decided by the reproduction test | None |
| MERGE | Verdict becomes MERGE | Refusal item closes | None |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/merge_controller.py:219-258` -- `_refusal_item`: clears on quiet or `snapshot.checks is None and code in {checks_unreadable, pr_unavailable}`; on a context or role difference it calls `clear_item` then falls through to events and `raise_item`, and raises only when `delivered.created`. Change the same-owner branch to update in place (`raise_item` already replaces the context of a state-backed active item and keeps the id) and make sure an update still happens when the events already exist (a reason that returns).
- `src/plotroom/core/merge_controller.py:259-345` -- `reconcile_merge_controller`: loop that calls `_refusal_item` after `log_verdict`; read to see which transitions clear items (ineligible PR, MERGE, `ACTIVE_MERGE_ITEMS`).
- `src/plotroom/core/unit_of_work.py:466-505` -- `raise_item`, `clear_item`, `active_item`; `save_item` writes one change row per call. Do not change.
- `tests/test_merge_controller_e2e.py` (items and refusals around `merge_refusal`, helpers `next_items`, `events`, repository fixture with `refresh()`), `tests/test_controller_fixture_merge.py`.

## Tasks & Acceptance

**Execution:**
- [ ] `tests/test_merge_controller_e2e.py` (or a new focused test file beside it) -- reproduce first: (a) same reason across several `refresh()` evaluations asserts one item id and no extra change rows, (b) the reason changes between evaluations, (c) `checks_unreadable` evidence gap while an item is open. Record in Implementation Notes which fail before the change -- proves the cause
- [ ] `core/merge_controller.py` -- in-place update for a changed reason and the persistence rule the reproduction supports -- keeps one item open
- [ ] tests -- owner change and quiet-reason rows

**Acceptance Criteria:**
- Given a fixture PR whose refusal holds across several evaluations, when the controller reconciles each time, then one `merge_refusal` item stays open with the same id and no close or reopen change rows.
- Given the reason changes for the same owner, when reconciled, then the item is updated in place and never observed closed in between.
- Given the refusal clears, when reconciled, then the item closes.

## Implementation Notes

## Plan Change Log

## Review Triage Log

## Verification

**Commands:**
- `uv run pytest tests/test_merge_controller_e2e.py tests/test_controller_fixture_merge.py tests/test_merge_gate_rule1.py` plus the new tests -- expected: all pass
- `uv run ruff check src tests && uv run pyright` -- expected: clean
