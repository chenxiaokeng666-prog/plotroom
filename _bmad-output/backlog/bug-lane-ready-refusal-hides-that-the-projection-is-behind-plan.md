---
title: "lane_ready's refusal names the projected head and says when the projection is behind"
type: bugfix
ticket: 'bug-lane-ready-refusal-hides-that-the-projection-is-behind'
created: '2026-12-01'
status: built
baseline_revision: 'd4ad76499e476ef1216a571334b6a4ba1d50178c'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** For up to a poll after a push, `lane_ready` refuses the new head with a message that reads as if the PR or head were wrong.

**Approach:** The refusal names the head the projection holds for the PR and when the projection was last current. The ledger then reads the PR from GitHub, outside the transaction, and adds that the projection is behind only when GitHub confirms the given head.

## Boundaries & Constraints

**Always:** Refuse exactly when the old code did; the refusal stays a `conflict`. A failed or slow read leaves the factual message alone and asserts no reason.

**Never:** Read GitHub inside the writer's transaction, let the read delay the refusal past 5 seconds, or accept the head on the strength of the read.

</frozen-after-approval>

## Code Map

- `src/plotroom/core/lanes.py` -- `HeadMismatch`, `_projection_mismatch` (all refusal wording)
- `src/plotroom/core/ledger.py` -- `read_pull_head` hook, `_explain_head_mismatch` in `execute`
- `src/plotroom/adapters/github/details.py` -- `GitHubDetailPoller.read_pull_head`; `src/plotroom/app/serve.py` wires it
- `tests/test_lane_ready_projection.py`

## Tasks & Acceptance

- Given a head the projection has not polled, when `lane_ready` is called, then the refusal gives the projected head, the PR number and the projection's as-of time (the PR list cursor's, else the row's).
- Given a fresh read that returns the given head, then the refusal also says the projection is behind. Given a read that returns another head, it says the given head is not GitHub's. Given a read that fails, times out, finds the PR closed or returns a malformed head, then it adds nothing.
- Given a PR number the projection lacks, a closed PR, a different PR on the lane's branch or another branch, then the refusal says so, with no read.
- Given the matching head, then the lane is ready as before.

## Implementation Notes

- Reproduced against the code: the old message was one fixed string for every mismatch.
- The read is the same `GET /pulls/{n}` the clerk's on-demand gate recheck makes, and it honors the rate-limit cooldown.

## Verification

**Commands:**
- `uv run pytest -q tests/test_lane_ready_projection.py tests/test_checklists.py tests/test_checklist_lifecycle.py tests/test_lanes.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the lane.

- medium, patched: every refused `lane_ready` made a GitHub call, so a retry loop could spend the rate limit; the read is not repeated for 10 seconds per PR (see the Kody entries below).
- low, patched: `docs/features.md` said every mismatch names the held head; only the same-PR case does, and the text now says what the other cases say.
- Kody review, patched: a cached head could be shown as current confirmation. A caller inside the 10-second window now gets no diagnosis (None) instead of the cached head; `test_a_retry_loop_is_not_answered_with_a_head_that_may_have_moved`.
- Kody review, patched: overlapping refusals each started a GitHub read; callers during a read now share one task, shielded from any one caller's cancellation; `test_callers_that_arrive_during_a_read_share_it`.
- Kody review, patched: two open PRs on the lane's branch were reported as a head mismatch; the refusal now says the projection has no single open PR there; `test_two_open_prs_on_the_lanes_branch_are_not_called_a_head_mismatch`.
- Copilot review, patched: the throttle answered a newly pushed head with another head's read; reads are now throttled and shared per PR and given head, so a new head always gets its own read; `test_a_newly_pushed_head_gets_its_own_read_inside_the_throttle_window`.
