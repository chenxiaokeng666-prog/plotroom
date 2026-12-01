---
title: 'Merge records with the merger and auto-merge'
type: feature
ticket: '9'
created: '2026-11-30'
status: built
baseline_revision: '2d87441f37dc216dc73e5d0b7e74cfa7ec088705'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

**Problem:** A merged PR's row holds the merge commit but not when it merged, who merged it, or whether GitHub auto-merge was armed, so the orchestrator cannot tell a hand merge from an auto-merge.

**Approach:** Extend the merge-commit backfill read (batch 1's #272) to return one merge record, and store it on the pull request row.

## Boundaries & Constraints

**Always:** Complete a record read late on a later poll; never replace a recorded merge commit, time or merger (the auto-merge fields follow the latest read until the record completes); keep the read bounded by the existing attempt cap and, for the merger alone, to rows updated in the last 14 days.

**Never:** Add a second read per merge, change the merge gate or the MERGE_OBSERVED event, or log provider payloads.

</frozen-after-approval>

## Code Map

- `src/plotroom/core/github.py` -- `MergeRecord`, new `PullRequest` fields, `apply_merge_sha_backfill`, projection keeps the fields
- `src/plotroom/adapters/github/read.py` -- `pull_merge_record`: GraphQL `mergedBy` and the auto-merge timeline
- `src/plotroom/adapters/github/details.py` -- backfill passes the record
- `src/plotroom/adapters/store_sqlite/github_sql.py` and migration `0025_merge_records.py` -- columns, pending selection (commit or merger missing)
- `tests/test_merge_records.py` -- hand merge, auto-merge, disabled, late merger, list poll keeps the record

## Tasks & Acceptance

**Execution:**
- [x] Core, adapter, store and migration changes above
- [x] Tests for the Verify line

**Acceptance Criteria:**
- Given a fixture hand merge and an auto-merge, when the detail poller runs, then each row shows commit, time, merger and auto-merge fields within one poll.
- Given GitHub returns the merger late, when a later poll runs, then the row is completed and then not read again.

## Implementation Notes

The last enable or disable event on the PR timeline decides "armed". A row is pending until it has both the merge commit and the merger; the existing five-attempt cap ends the retries.

## Verification

**Commands:**
- `uv run pytest -q tests/test_merge_records.py tests/test_merge_sha_backfill.py tests/test_migrations.py` -- expected: pass
- `uv run ruff check` and `uv run pyright` -- expected: clean

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the coordinator's lane.

- medium, patched: merger-only rows queued ahead of rows still lacking a merge commit (starvation). The pending query now orders rows without a merge commit first; `test_rows_missing_a_merge_commit_are_read_before_rows_missing_only_a_merger`.
- low, patched in the plan: auto-merge fields overwrite earlier values. Kept on purpose, because the timeline can lag; the plan's Always line now says the commit, time and merger are never replaced and the auto-merge fields follow the latest read until the record completes.
- seen during build, patched: the merger read would have walked all history, so it covers only rows updated within 14 days; the "No merge commit" warning now says merger when only the merger is missing.
- Kody review, high, patched: the timeline filter used the wrong GraphQL enum names (`AUTO_MERGE_ENABLED`); GitHub's are `AUTO_MERGE_ENABLED_EVENT` and `AUTO_MERGE_DISABLED_EVENT`. Mocked bodies hid it; a test now pins the names, and the live witness is the real check.
- Copilot review, patched: auto-merge armed with squash or rebase uses its own timeline events (`AUTO_SQUASH_ENABLED_EVENT`, `AUTO_REBASE_ENABLED_EVENT`); the query and the armed test now cover all three enabled variants.
