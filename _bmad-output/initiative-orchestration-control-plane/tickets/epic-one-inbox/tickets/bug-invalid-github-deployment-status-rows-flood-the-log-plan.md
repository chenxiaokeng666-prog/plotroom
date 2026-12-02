---
title: 'Invalid GitHub deployment status rows flood the log'
type: bugfix
ticket: 25
created: '2026-12-02'
status: built
baseline_revision: 'ad2a6603252af9e257472d98892b2a90939424d2'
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

**Problem:** `poll_deployments` logged "GitHub deployment status row was invalid" once for every bad row, with no reason. A busy repository produced 162 of them in bursts about 0.3 s apart, and none said what was wrong.

**Approach:** Count the rows a poll rejects by kind and reason, and log one line per kind and reason when the poll ends, with the reason and the count. Rows that validate are still recorded exactly as before.

</frozen-after-approval>

## Implementation Notes

- `adapters/github/deployments.py`: a small `_Rejects` counter is created per poll and passed to `_poll_statuses`. It records `(kind, reason)`, where kind is `deployment row` or `deployment status row` and reason is the validator's fixed message, or `missing field <key>` for a `KeyError`. No provider value reaches the log. It reports in the poll's `finally`, so a rate-limited poll still reports what it saw.
- Candidates weighed and not chosen: logging only the first bad row (hides the count), and a per-process "seen" latch (a standing bad row would then never log again; once per poll is what the ticket asks for).
- A bad row that GitHub keeps serving on the newest page logs again on every poll. That is the specified cadence, one line a poll per reason.

## Review Triage Log

- Low, patched. The reason came from `str(exc)`, which is empty for some exceptions; it falls back to the exception's type name, and a reason is cut at 80 characters so a future validator message cannot grow the counter's keys.
- Medium, patched (independent reviewer). A deployment with a bad `sha` failed inside the status read and logged the generic "status refresh failed" line, unaggregated and indistinguishable from a network failure; the sha is now checked with the id and counted as an invalid deployment row, with a test.
- Medium, patched (Kody). A deployment with a bad sha that both the newest slice and the sweep carried was counted twice; rejected deployment ids are now remembered for the poll, with a test.
- Low, left. A bad row GitHub keeps serving on the newest page logs one line per reason on every poll; that is the specified cadence.

## Verification

**Commands:**
- `.venv/bin/python -m pytest tests/test_deploy_status.py -q` -- expected: pass; the flood test fails on the baseline, which logs a line for every bad row
