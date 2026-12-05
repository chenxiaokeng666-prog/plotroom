---
title: 'Finalize missing JUnit reports on completed Actions attempts'
type: bugfix
ticket: '31'
created: '2026-12-05'
status: built
baseline_revision: '9ae30abe723494233872892cf4383771a7a5e38e'
route: oneshot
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

**Problem.** Merged pull requests can spend repeated detail passes looking for JUnit artifacts from completed workflow attempts.

**Approach.** Finalize verified artifact absence using the existing run and job reads. Keep missing artifacts on active attempts eligible for bounded retries and release merged pull requests when their checks are final.

</frozen-after-approval>

## Implementation Notes

The direct job read identifies the exact attempt. The already fetched workflow run supplies its latest attempt number and status. A newer attempt certifies the earlier one ended. Keep the current merged-detail watermark mechanism for legacy stores that already have a hold.

The detail pass preserves a pending state throughout the existing cooldown. A verified
absence keeps annotations and the final state survives a failed check-list refresh. The
regressions failed against the original code at the state and merged-hold assertions.

## Plan Change Log

## Review Triage Log

- Medium, patched. Legacy misses without state are due on the next eligible lookup. A
  restart test now places one beside a deferred read on the same merged head.
- Medium, patched. An annotation gap preserves an outstanding read. The regression
  repeats the gap before a successful lookup resumes.
- Medium, patched. An exact job's final result survives a missing completion timestamp.
  Matching a known timestamp when both reads have one preserves check identity.

- Medium, patched after Kody review. An incomplete prior check list retains open JUnit
  state for queue tracking when the current annotation read fails.
- Medium, patched after Kody review. A matching active attempt honors its cooldown when
  GitHub omits the completion timestamp.

## Verification

- Run targeted JUnit regressions before and after the change. Exercise a completed current attempt, a superseded attempt, a running or queued attempt, and an already held merged pull request.
- Run `uv run pytest -n auto`, both Ruff checks, dependency check, and Pyright.
- Result. All 2,994 tests passed after the review updates. Ruff, depcheck, and Pyright passed.
