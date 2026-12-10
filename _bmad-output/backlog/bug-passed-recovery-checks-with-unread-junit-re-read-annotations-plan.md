---
title: Passed recovery checks with unread JUnit re-read annotations
type: bugfix
ticket: 50
created: '2026-12-10'
status: built
baseline_revision: 6272431d8a482bcaed683bc480f529fae91b9e2c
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

**Problem** Passed recovery checks can repeatedly request annotations when unread JUnit means there is no confirmed pass evidence to store.

**Approach** In `src/plotroom/adapters/github/ci.py`, use the cached successful annotation read for the same complete check and annotation count. Preserve unknown pass evidence and final causes, and allow temporary lookups to follow their cooldown and budget. Cover all four unread states, an incomplete read, and a rising count that reveals a pass notice with repeated mocked polls in `tests/test_github_junit.py`.

</frozen-after-approval>

## Implementation Notes

The change fits the existing cache-hit path. The stored annotation count already proves that the annotation response completed successfully.

The fallback checks the cached fields and Actions identity before reconstructing an empty annotation result for unread JUnit. All six mocked poll cases recorded excess annotation calls before the change.

## Plan Change Log

## Review Triage Log

- Low, patched. Two polls without a completion time could compare as equal. A prior poll missing its explicit head could also supply cached annotations. Require a known completion and a prior poll that did not carry forward its JUnit identity. Two more regression cases reproduced the extra cache hits before the patch.

## Verification

- `uv run pytest tests/test_github_junit.py` covers request counts, final causes, and retries.
