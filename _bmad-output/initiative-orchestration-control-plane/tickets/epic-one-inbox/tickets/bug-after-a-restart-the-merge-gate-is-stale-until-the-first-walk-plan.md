---
title: "A restart reconciles open PRs at once, and merge-fact backfill moves in batches"
type: bugfix
ticket: 'bug-after-a-restart-the-merge-gate-is-stale-until-the-first-walk'
created: '2026-12-01'
status: built
baseline_revision: '6f1684c0ecab5df6e4e0bacc1d4f5c1370fa0153'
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

**Problem:** After a restart the merge gate calls open PRs `pr_stale` until the next scheduled full walk, and the merge-fact backfill reads two PRs per poll, so 760 merged PRs would take hours.

**Approach:** The first poll of every process is a full walk, so each row is as fresh as that poll; the backfill reads up to ten PRs per poll within an eighth of the gate's freshness window.

## Boundaries & Constraints

**Always:** Keep the cursor, retry and rate-limit rules of #273 and #272 (a walk that fails leaves the next poll owing one). Keep the backfill's order (recent merges first), attempt caps and exhaustion rules.

**Never:** Let the backfill outlast the freshness window it protects, or leave older merged PRs without a merger (the ticket's Verify line asks for them).

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/__init__.py` -- `GitHubPoller._reconciled`, `poll`, `_walk`
- `src/plotroom/adapters/github/details.py` -- `MAX_MERGE_SHA_READS`, `_backfill_merge_shas`
- `deploy/epic_two_archived.py`, `tests/test_epic_two_acceptance.py` -- the archived witness imported the removed 14-day constant; it now always expects the pinned merge record
- `tests/test_github_first_walk.py`, `tests/test_merge_sha_backfill.py`

## Tasks & Acceptance

**Refined acceptance (settled here; the bug is `refined: false`):**
- **Cause, found by reading the code.** An incremental poll reads only rows updated since the watermark, so an open PR nobody touched keeps the `as_of` of the last full walk. The gate accepts a row that old for `pull_max_age` (62 polls) because a walk runs every 60th poll; a restart after downtime leaves such rows older than that, and the next walk may be an hour away. The backfill read two PRs per poll (about 6 hours for 760 PRs at 60 seconds).
- Given a restart after downtime, when the first poll finishes, then every open PR's `as_of` is that poll's time; the poll after it is incremental again. Given a first walk that fails, then the next poll walks again.
- Given a long merge history, then each poll reads at most 10 merge records, none read twice once whole, and a history of `n` PRs finishes in `ceil(n / 10)` polls (760 PRs: 76 polls, about 76 minutes at the default 60 seconds, 600 reads an hour at most).

## Implementation Notes

- `checks_stale` after a restart is read from the code, not reproduced: the details pass that follows the first poll refreshes the active PRs' checks (oldest first, 17 a poll), so the evidence is fresh a pass later. The restart's full walk now delays that pass by the walk's length; the backfill no longer delays the next poll. No separate change was made for checks.
- The backfill shares an eighth of `max_age` (a quarter of a poll interval) across its reads, and no read starts with under 0.2 s left, because a clipped read only counts as a try. The job-log and Kodus reads each take their own quarter, so the three together stay under the window.
- Changed from #281: the merger read no longer stops at PRs updated in the last 14 days, because #307's Verify line asks for older PRs' mergers and the bounded rate now finishes the history. Each PR still costs at most 5 reads. The one-line revert is the `merged_by IS NULL` condition in `PENDING_MERGE_SHAS`.

## Verification

**Commands:**
- `uv run pytest -q tests/test_github_first_walk.py tests/test_merge_sha_backfill.py tests/test_github.py tests/test_github_details.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the lane.

- low, patched: a read clipped by a nearly spent deadline would only count as a try; no read starts with under 0.2 s left; `test_no_read_starts_when_too_little_of_the_window_is_left`.
- medium, patched: the backfill, job-log and Kodus budgets could stack past the window; the backfill takes an eighth of it, so the three stay under it.
- low, patched: an orphaned comment about the 14-day window is gone, and the docs now give the real read order and say the 76-poll figure assumes every read succeeds.
- low, left: `github_pending_merge_shas` keeps its unused `as_of` argument, because it is part of the store port and removing it touches four files for no behavior.
- low, patched: the docs said open pull requests have fresh evidence after the walk; they now say the rows are fresh and checks follow on the details pass, 17 PRs at a time.
- CI, patched: the 14-day constant was imported by `deploy/epic_two_archived.py`, which my greps of `src`, `tests` and `docs` missed; both Python checks failed on the import and nothing else. The witness now expects the pinned record for any age; `tests/test_epic_two_acceptance.py` passes.
