---
title: Give the reason an owned CI job log is unavailable
type: bugfix
ticket: '28'
created: '2026-12-04'
status: built
baseline_revision: c23e66741e14032eac701bde568f3ef336c74062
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

**Problem:** A worker can read its PR's CI and still receive an ownership refusal for a job whose log is unavailable.

**Approach:** Give a reason when current check evidence ties the job to an open PR the session can read. Preserve the ownership response when that association cannot be proven, and preserve which logs can be served.

</frozen-after-approval>

## Implementation Notes

- The change fits the oneshot route. Extend the bound-lane regression, share the poller's eligibility rules with the log reader, and document the worker-facing responses.
- The bound-lane regression failed on all five new refusal messages against the baseline. It also verifies the same refusal for foreign and unknown IDs and reads a kept failed log. The poller regression exercises both failed and timed-out logs.
- The existing job-only request leaves jobs without a recorded association to an owned PR indistinguishable from foreign jobs. A known job can get retry guidance while its completion or log is pending.

## Plan Change Log

## Review Triage Log

- Medium, patched. A rerun can supersede a canceled job while the complete snapshot still identifies its PR. Match the older job for a refusal, and keep using the latest checks for eligibility. The superseded-job regression failed before this patch.
- Low, patched. The poller can exhaust download attempts. Make the missing-log retry conditional on collection still being pending.
- Medium, patched after Kody review. The selection key can also group distinct jobs of the same name. Use the older check's recorded outcome or retention exclusion without inferring that a rerun occurred. Both regression cases failed before this patch.

## Verification

- Run the bound-session test against the original code and confirm it fails on the new refusal messages. After implementation verify canceled, successful, ignored, pending, failed-without-log, kept failed, and kept timed-out jobs. Compare foreign and unknown refusals for equality.
- Run `uv run pytest -n auto`, `uv run ruff check src tests`, `uv run ruff format --check src tests`, `uv run python tests/depcheck.py`, and `uv run pyright`.
