---
title: 'lane_start names the assigned items, and a finished lane releases its items'
type: feature
ticket: '39'
created: '2026-12-05'
status: built
baseline_revision: '05090fd2d7581c9c10eba6d5f077e91a95c18e25'
route: oneshot
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `lane_start` refuses with "one or more work items are already assigned", naming neither the item nor the lane, and every lane that is not archived keeps its items, including lanes whose PR merged and whose checklist is done.

**Approach:** Chosen option for AC2: the item is free to assign. A lane is finished when its checklist is active (its PR merged) and has no open steps; `lane_start` ignores a finished lane's items, and refuses for the rest with each item and the lane holding it. A lane with no checklist keeps its items (#382 covers telling such a lane's merge apart). The finished lane is not changed: it keeps its items and its archive proposal until it is archived, and the idle-worker condition still counts its items as assigned. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

</frozen-after-approval>

## Implementation Notes

Oneshot: about 50 lines of source: `lane_finished` and `_held_items` in `src/plotroom/core/lanes.py`, and `work_item_holders` through the store port, the SQLite transaction, the unit of work and the test fake.

## Verification

**Commands:**
- `uv run pytest -q tests/test_lane_item_release.py tests/test_work_items.py` -- expected: pass

- Before the change, on unchanged source: every test in `tests/test_lane_item_release.py` failed (the old refusal named no item or lane, and a finished lane still held its items).

## Review Triage Log

One quick lens. high 0, medium 1, low 3, false 0.

- medium, patched: the refusal said a merged lane with no open steps releases its items, which reads as covering a lane with no checklist; it now says such a lane keeps them until archived.
- low, patched: a lane started with one item listed twice was named twice; holders are de-duplicated; `test_an_item_listed_twice_is_named_once`.
- low, patched: no test had an item with a finished and an unfinished holder; `test_a_finished_lane_releases_its_items` now starts a third lane and the refusal names only the unfinished one.
- low, patched: the docs now say the `idle_worker` item still counts a finished lane's items until it is archived.
- AC2's choice goes in the PR body.
