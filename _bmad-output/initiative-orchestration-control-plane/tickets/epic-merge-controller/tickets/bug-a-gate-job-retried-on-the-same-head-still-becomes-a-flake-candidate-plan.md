---
title: 'A gate job retried on the same head still becomes a flake candidate'
type: bugfix
ticket: 28
created: '2026-12-01'
status: built
baseline_revision: 'fcfb4fbef0a127801c2382fa7fbe2ef783ee4283'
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

**Problem:** `ignore_checks` keeps a named job out of PR unchanged-path flake candidates, but a job that fails and then passes on a retry on the same head becomes a `same_head_pass` candidate whatever `ignore_checks` says. A merge-policy job that a workflow re-runs once main turns green behaves exactly like that. `record_same_head` never consulted the setting, and the docs said it was ignored on purpose.

**Approach:** `record_same_head` takes the ignored names and skips a failure whose job is named, for annotated and check-level candidates alike. The detail poller passes `ignore_checks` from the merge gate policy. An unnamed job that retries on its head still opens a candidate. Cross-main candidates (`main_unchanged_test_pass`) are out of scope and keep ignoring the setting.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected |
|----------|---------------|----------|
| Named job fails then passes on one head | name in `ignore_checks` | no candidate, annotated or check-level |
| Unnamed job does the same | name not in `ignore_checks` | candidate opens |
| Name differs only by case | `Test` against `test` | candidate opens (exact match, as for PR candidates) |

</frozen-after-approval>

## Implementation Notes

- Route oneshot: a keyword argument in `core/merge_flakes.py`, one call site in `adapters/github/details.py`, tests in `tests/test_merge_flakes.py` (the unit cases and one through the real poller), and the flake section of `docs/features.md`.
- `record_same_head` also runs for main-history check reads, so a named job is ignored there as well; the ticket's "no candidate of any kind" reads the same way.
- Main-history pairs reach `record_main_flakes`, which also emits `same_head_pass` candidates when a run's retry has the same head. It now takes the ignored names too and drops only those candidates, keeping the `MAIN_FLAKE_EVENT` proof and the cross-main candidates (found in PR review).

## Plan Change Log

## Review Triage Log

- No findings against the change: exact-name match agrees with PR candidates, annotated and check-level candidates are both skipped, main recovery is unaffected.
- Docs nit, patched: "ignores" read two ways in the flake section; now "does not consult".

## Verification

**Commands:**
- `.venv/bin/python -m pytest tests/test_merge_flakes.py -q` -- expected: pass; the named-job cases fail on the baseline
