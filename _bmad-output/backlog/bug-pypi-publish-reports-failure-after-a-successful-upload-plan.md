---
title: 'Verify PyPI with a bounded backoff that outlasts the index lag'
type: bugfix
ticket: 'bug-pypi-publish-reports-failure-after-a-successful-upload'
created: '2026-12-01'
status: built
baseline_revision: '8a6c41042969bb0cd49054fbedaab5b7cbcad370'
route: oneshot
route_source: auto
risk: low
review: ''
review_source: ''
lenses_ran: []
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `verify_pypi` polls six times, five seconds apart. In run 46676467215 the upload finished at 15:16:22, verify gave up at 15:16:47, and the rerun at 15:18:30 found the files, so PyPI lagged between 25 seconds and about two minutes.

**Approach:** Poll until a deadline of ten minutes with a growing delay (5, 10, 20, then 30 seconds, never past the deadline), retrying transient reads. Fail at once on a different or yanked file; on timeout name the missing files and the elapsed time.

## Boundaries & Constraints

**Always:** Total wait fits inside the job's 20-minute timeout.

**Never:** No change to hash checks or `missing_packages`; no live PyPI call in tests.

</frozen-after-approval>

## Tasks & Acceptance

- [ ] `deploy/release_publish.py` -- `verify_pypi` with deadline and backoff
- [ ] `tests/test_release_publish.py` -- sleep and clock patched

**Acceptance Criteria (refined):**
- Given files that appear after more than six old tries, when verify runs, then it passes.
- Given a file that never appears, then it fails after the deadline naming the missing file and the elapsed seconds.
- Given a partial set, then it keeps waiting for the rest.
- Given a different hash or a yanked file, then it fails at once without sleeping.
- Given a transient 5xx or network error, then it retries within the deadline.

## Implementation Notes

- Oneshot: one function and its tests, about 40 lines.

## Verification

**Commands:**
- `uv run pytest tests/test_release_publish.py` -- expected: pass
- Built: https://github.com/mgd43b/plotroom/pull/303
