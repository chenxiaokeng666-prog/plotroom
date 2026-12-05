---
title: 'A checklist step can close as soon as GitHub confirms the merge'
type: feature
ticket: '38'
created: '2026-12-05'
status: built
baseline_revision: 'd9f3397e556ba7ea145e72ff24885acc227f7ec6'
route: full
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

**Problem:** A lane's checklist activates only when the projection sees its PR merged, so a step closed right after the merge is refused with "the lane has no active checklist" for up to a poll.

**Approach:** As `lane_ready` does for a head (#368), a `checklist_done` on a lane whose checklist is pending raises a refusal the ledger answers with a fresh read of GitHub, outside the transaction. When GitHub reports the PR merged on the checklist's branch at its head, the row goes through the poll's own projection (`apply_pull_read`) in the command's transaction, which activates the checklist, and the step closes in the same call. The result says `"merge": "confirmed_live"`. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

## Boundaries & Constraints

**Always:** Read only when a pending checklist exists. Refuse, naming GitHub's answer, when the PR is open or closed without a merge; refuse with "could not be confirmed" when the read fails, is throttled or is held by the rate-limit floor. A refusal writes nothing. The read counts toward the on-demand spend.

**Never:** Read inside the writer's transaction. Activate on anything but a fresh read of a merge at the checklist's head. Activate the checklist directly instead of projecting the row.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Merged, not polled | pending checklist, GitHub: merged at its head | row merged, checklist active, step closed, `merge: confirmed_live`; the catching-up poll writes nothing | none |
| Already polled | active checklist | closes as today, no read | none |
| Not merged | GitHub: open or closed | refused, says GitHub's state, not merged | nothing written |
| No answer | read None, raises, or no reader | refused: could not be confirmed | nothing written |
| Other head | GitHub: merged at another head | refused, names both heads | nothing written |
| No checklist | lane ready without one | refused as today, no read | nothing written |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/lanes.py` -- `MergeNotProjected` (a `ProjectionRefusal`), raised by `checklist_done` for a pending checklist
- `src/plotroom/core/ledger.py` -- `execute` handles it beside `HeadNotProjected`; `_read_unprojected_merge`; `read_pull`
- `src/plotroom/adapters/github/details.py` -- `read_pull`, any state, sharing `read_open_pull`'s throttle and spend label
- `src/plotroom/core/unit_of_work.py` -- `merge_confirmed_live`, so the handler can say which path ran
- `src/plotroom/app/serve.py`, `src/plotroom/core/catalog.py` -- wiring

## Tasks & Acceptance

**Execution:**
- [x] the files above
- [x] `tests/test_checklist_merge_confirm.py` -- the matrix rows and the read of a merged PR
- [x] `docs/features.md`, `docs/tools.md`, `docs/running.md`

## Implementation Notes

- Before the change, on unchanged source: 6 of the 8 tests in `tests/test_checklist_merge_confirm.py` failed; the two that passed are the "already polled" and "no checklist" rows, which keep today's behavior.

## Verification

**Commands:**
- `uv run pytest -q tests/test_checklist_merge_confirm.py tests/test_lane_ready_projection.py tests/test_github_rate_floor.py tests/test_checklist_lifecycle.py tests/test_checklists.py` -- expected: pass

## Review Triage Log

One quick lens. high 0, medium 2, low 5, false 1.

- medium, patched: a close naming a missing step or a blank `ref` read GitHub first, and a merged answer was rolled back by the step refusal, so a corrected retry inside 10 seconds got "could not be confirmed". The step and `ref` are checked before the refusal; `test_a_close_that_would_fail_anyway_is_refused_without_a_read`.
- medium, patched (docs): "the next poll drops the checklist" is wrong for an update-behind merge, which the poll carries forward and activates. The docs and the test now say the next poll decides. The live confirm stays at the checklist's head, as the frozen matrix's "Other head" row says; confirming an update-behind merge live would need the head-merge read too, and the poll handles it.
- low, patched: the new docs paragraph ran into the next one.
- low, patched: when a poll moved the row during the read, the refusal dropped GitHub's answer; it now says GitHub reports the PR merged and to retry.
- low, patched: the mismatch message always named the head; it now names what differs.
- low, patched: `ProjectionRefusal`'s docstring and the `checklist_done` tool description.
- low, patched: no test of `read_pull`'s 10-second repeat; `test_a_repeat_read_inside_the_window_says_nothing`. The rate-limit floor hold is the shared `cooling_down()` path `read_open_pull` already tests.
- false: `test_checklist_lifecycle.py:86` still matches; with no reader wired the close is refused with the longer message, which contains "no active checklist".
