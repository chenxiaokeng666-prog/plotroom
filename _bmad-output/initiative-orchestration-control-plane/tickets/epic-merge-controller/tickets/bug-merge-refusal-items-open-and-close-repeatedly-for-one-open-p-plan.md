---
title: "merge_refusal items open and close repeatedly for one open PR (#277)"
type: bugfix
ticket: '23'
created: '2026-11-30'
status: built
baseline_revision: 'a46cd5927f45f9302bcc77d143b3c6db3085042e'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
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

- `src/plotroom/core/merge_controller.py` (`_refusal_item`, now from line 238 with its helpers `_transient_gap` and `_was_gap` above it; baseline lines 219-258) -- `_refusal_item`: clears on quiet or `snapshot.checks is None and code in {checks_unreadable, pr_unavailable}`; on a context or role difference it calls `clear_item` then falls through to events and `raise_item`, and raises only when `delivered.created`. Change the same-owner branch to update in place (`raise_item` already replaces the context of a state-backed active item and keeps the id) and make sure an update still happens when the events already exist (a reason that returns).
- `src/plotroom/core/merge_controller.py` (`reconcile_merge_controller`, now from line 294; baseline lines 259-345) -- `reconcile_merge_controller`: loop that calls `_refusal_item` after `log_verdict`; read to see which transitions clear items (ineligible PR, MERGE, `ACTIVE_MERGE_ITEMS`).
- `src/plotroom/core/unit_of_work.py:466-505` -- `raise_item`, `clear_item`, `active_item`; `save_item` writes one change row per call. Do not change.
- `tests/test_merge_controller_e2e.py` (items and refusals around `merge_refusal`, helpers `next_items`, `events`, repository fixture with `refresh()`), `tests/test_controller_fixture_merge.py`.

## Tasks & Acceptance

**Execution:**
- [x] `tests/test_merge_controller_e2e.py` (or a new focused test file beside it) -- reproduce first: (a) same reason across several `refresh()` evaluations asserts one item id and no extra change rows, (b) the reason changes between evaluations, (c) `checks_unreadable` evidence gap while an item is open. Record in Implementation Notes which fail before the change -- proves the cause
- [x] `core/merge_controller.py` -- in-place update for a changed reason and the persistence rule the reproduction supports -- keeps one item open
- [x] tests -- owner change and quiet-reason rows

**Acceptance Criteria:**
- Given a fixture PR whose refusal holds across several evaluations, when the controller reconciles each time, then one `merge_refusal` item stays open with the same id and no close or reopen change rows.
- Given the reason changes for the same owner, when reconciled, then the item is updated in place and never observed closed in between.
- Given the refusal clears, when reconciled, then the item closes.

## Implementation Notes

**Reproduction (before the change).** The tests are in the new `tests/test_merge_refusal_items.py`, which drives the ledger with the `observe` and `runtime_for` helpers (a PR whose refusal holds, changes, goes quiet, or loses evidence). With only the tests written, 6 of 10 failed and 4 passed:

- Failed, reason change (same owner, new code, new detail, and a lane-owned item): the item closed and a new id opened (open, closed, open rows) instead of one in-place update. This is the first mechanism in the Intent.
- Failed, quiet reason then the same actionable reason returning: the item closed on `checks_pending` and never reopened, because the reported and delivered events already existed and `raise_item` ran only when `delivered.created`. Found by the reproduction; it is the Code Map's "a reason that returns" case.
- Failed, evidence gap (`github_error` set, giving `pr_unavailable`, and an incomplete checks resource, giving `checks_unreadable`, both with the checks resource present): the open item was closed and replaced by a gap-reason item. The `snapshot.checks is None` clear is the second mechanism, and the gap also replaced the reason when the checks resource was present.
- Passed before the change (kept as regression guards): a refusal that holds across several evaluations keeps one item (the identical-context early return), an owner change closes and reopens, a MERGE verdict closes the item, and a moved head during an outage does not hold the old head's item.

So the cause is the two mechanisms in the Intent plus the returning-reason gap above; the plan covers all of them and the cause is within it.

**Change** (`core/merge_controller.py`, `_refusal_item` only):
- A changed reason for the same owner now goes through `raise_item`, which keeps the id and writes one change row. The close-and-reopen is kept only when the owner (role) changes.
- `raise_item` now runs whether or not the reported and delivered events were just created, so a returning reason reopens the item. The events stay one per head, reason and recipient.
- A transient evidence gap holds an open item: `pr_unavailable`, and `checks_unreadable` only when the checks resource records no provider refusal (`recorded_refusal` from `core/github_projection.py`). The item keeps its prior reason until MERGE, a quiet reason, ineligibility, a head change, or a different actionable reason. A refusal-backed `checks_unreadable` (for example a recorded 403) is an ordinary reason: it updates the item in place and is never held. A held item whose own reason was a gap is not held again (`_was_gap`), so the next reason replaces it.
- If the owner changes during a gap, the old item closes and the new owner's item opens carrying the held reason (the open item's reason), not the gap; events stay one per head, reason and recipient.
- With no open item the gap codes behave as before (opened when the checks resource is present, nothing when it is absent).

**Review fixes.** The first version held any `checks_unreadable` with no end and replaced the held reason on an owner change. The tests now cover a gap that persists across several evaluations then clears, `checks_unreadable` turning into `pr_unavailable` while held, an owner change during a gap, a recorded-403 `checks_unreadable` not held, a same-owner head change updating in place, and the item checked during an outage.

**Not changed.** The gate, its verdicts and reason codes, `unit_of_work.py`, and which PRs are gated. An outage that arrives while a PR has no refusal item still opens a `pr_unavailable` item when the checks resource is present, as before; the matrix names only the open-item case.

## Plan Change Log

## Review Triage Log

Quick lens, pass 1: 8 findings.

| Verdict | Route | Finding and action |
|---|---|---|
| medium | patch | the evidence-gap hold had no end and could hide a permanent blocker (a recorded provider refusal); only transient gaps hold now: `pr_unavailable`, and `checks_unreadable` without a recorded refusal |
| medium | patch | an owner change during a gap swapped the real refusal for a gap item; the new owner now gets the held reason |
| low | patch | tests did not hold a gap across evaluations, a gap turning into another gap, an owner change in a gap, a recorded refusal, or a same-owner head change; added |
| low | patch | the outage test only checked the item after the outage; it checks during it too |
| low | patch | stale Code Map line citations; fixed |
| low | none | other evidence-shaped reasons (`checks_stale`, `overlap_unreadable`, and similar) are not held; the plan names two codes, and they now update the open item in place instead of closing and reopening |
| low | none | a returning reason after a quiet close opens a new item with one delivered event for the head, reason and recipient; matches the plan |
| low | none | `_was_gap` recognizes a held gap item by its detail text; accepted for now, and noted as a possible cleanup |

## Verification

**Commands:**
- `uv run pytest tests/test_merge_controller_e2e.py tests/test_controller_fixture_merge.py tests/test_merge_gate_rule1.py` plus the new tests -- expected: all pass
- `uv run ruff check src tests && uv run pyright` -- expected: clean
