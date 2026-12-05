---
title: "Separate main CI evidence age from the dispatch wait"
type: bugfix
ticket: 34
created: "2026-12-05"
status: built
baseline_revision: d15dcf2f127d578d62641fe5941d1ebf27b21dc0
route: oneshot
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

With a 300-second poll, the 90-second dispatch grace also expires main CI evidence
for most of each poll. A pinned call exits on that refusal before it checks GitHub.

Use the existing poll-derived gate evidence window for main CI reads and keep the
configured grace for CI dispatch. Allow a pinned call to recover from an age-only
refusal by confirming against GitHub. For an unpinned call or a merge-ready
reconciliation, expired evidence still refuses. Keep existing TOML valid.

</frozen-after-approval>

## Implementation Notes

The ticket resolver found two existing plans for backlog ticket 29. A temporary
copy of ticket 34 in an isolated backlog resolved the ticket and canonical plan
name. The existing backlog entries were left intact.


The configured evidence window stays at twice the poll interval, with existing
measured-cadence widening. The gate distinguishes age from an unreadable or
incomplete CI resource, and the ledger allows live confirmation only for the
age refusal or ordinary MERGE. The controller checks the same effective window
when reconciling a ready item.

The pre-fix tests reproduced the late-poll refusal, a skipped live confirmation,
and the failure to identify expiration under the configured evidence window.
The end-to-end fixture stops its in-process daemon in a finally block.

## Plan Change Log

## Review Triage Log

Quick review. Three medium findings and one low finding, all patched.

- Medium. Reuse a newly projected main observation during final pinned
  evaluation so a concurrent tip movement cannot authorize the previous tip.
- Medium. Check freshness at the merge-ready write as well as verdict logging,
  and reconcile to a refusal when evidence expires at either point.
- Medium. Evaluate independent blockers before allowing a live refresh for
  expired main CI. Cover a duplicate lane PR and count its provider requests.
- Low. Assert the loaded 300-second config accepts evidence for a full poll,
  and check dispatch behavior for the default and an existing grace override.

Focused coverage exercises a projected move during live confirmation, a
main CI read aging during a merge-ready write, and the loaded TOML timings.


Kody's review on PR #406 added two findings, both patched.

- Keep the live main tip, CI and comparison together. Compare a conflicting
  projected tip's time with the start of the final live ref check. Refuse if
  that conflict may be newer. Cover both orders in the pinned-call test.
- Use a current comparison bound to the projected PR and tip to preserve a
  known overlap refusal during CI expiry. Cover the refusal and verify it
  makes no GitHub confirmation requests.

## Verification

- Covered at a 300-second poll with the default 90-second dispatch wait and a read
  near the end of the poll. Keep the post-grace CI read requirement.
- Exercise an expired main-only observation with both SHA pins. Confirm live CI
  and verify the unpinned gate and controller refuse under the same conditions.
- Verify the controller rechecks age at event append and verdict deduplication.
- Verify existing grace configurations and record the mapping in the config docs.
- Run `uv run pytest -n auto`, `uv run ruff check src tests`,
  `uv run ruff format --check src tests`, `uv run pyright`, and
  `uv run python tests/depcheck.py` before pushing.
