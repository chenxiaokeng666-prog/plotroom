---
title: Main CI dispatch grace
type: bugfix
ticket: 32
created: '2026-12-05'
status: built
baseline_revision: '477ff18db70bfe92be32e3608620515ee1e1f619'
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

With the tip wait enabled, an older green run can allow a merge while GitHub is still dispatching the configured workflow for a new tip. A late controller decision can also use a main CI read from before dispatch.

Hold an otherwise mergeable PR during a configurable grace period when the tip still has no run. Resume the existing behavior after the grace period with current evidence. Preserve behavior when the option is off.
</frozen-after-approval>

## Implementation Notes

Reuse the existing branch observation and tip-specific workflow lookup. Keep the first observation of a branch and SHA across reads of the same tip and cap the age of a main CI read independently of the measured polling window. Require a post-grace read to establish that a tip still has no run. Use a 90-second default, which covers the reported 25 to 77 second dispatch gap. Check freshness again at the verdict event's observation time. The live reader and pinned confirmation share the projection logic.

## Plan Change Log

## Review Triage Log

- Medium, patched. Record the tip in the branch projection so a failed configured workflow lookup preserves the start of the dispatch window. The recovery test also checks that returning to an old SHA starts a new grace period.
- Medium, patched. Check the CI age at the event timestamp and record a refusal if the read expired during the write. The controller test advances the clock between judgment and append.
- Low, patched. Document the observed dispatch range in the merge gate configuration.
- Patched the three Kody findings. Timestamp discovery after the branch request, share the latest tip transition across both readers, and guard readiness when the journal deduplicates a verdict.

## Verification

- Exercise the controller at the first no-run read, after the grace expires without another read, with a fresh post-grace read, and with stale CI despite otherwise fresh evidence. Exercise the default with the same evidence.
- Verify the tip-specific request distinguishes a completed run from no run and that configuration accepts a positive override.
- Run `uv run pytest -n auto`, both Ruff checks, depcheck, and Pyright before pushing. Watch the required PR checks and Kody review threads.

The pre-fix controller cases produced MERGE during dispatch and with an expired read. The default-off controls retained MERGE. The final verification passed all 2,990 tests, both Ruff checks, depcheck, and Pyright.
