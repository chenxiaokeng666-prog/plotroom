---
title: "Overlap stays unreadable when main is far past a PR's merge base (#275)"
type: bugfix
ticket: '21'
created: '2026-11-30'
status: ready-for-dev
baseline_revision: ''
route: full
route_source: auto
risk: high
review: ''
review_source: ''
lenses_ran: []
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `_net_paths` in `adapters/github/pull_comparison.py` raises when a compare response has 300 or more files (GitHub returns at most 300 files per page, so that is a page boundary, not a cap), or the status is not `ahead`. A comparison also comes back incomplete when the PR or main moves during the read. After the first failure nothing is written or logged: the resource stays incomplete with no cause, and `merge_gate` answers a bare `overlap_unreadable` forever for an old PR whose merge base is far behind main.

**Approach:** Read every page of a compare's files (up to GitHub's 3000-file limit), so a PR far behind main reaches an overlap verdict. When a comparison still cannot be read, record the cause on the resource, log it once per cause, retry what can change (a moving head) and stop re-reading what cannot until head or main moves. The gate's reason names the cause.

## Boundaries & Constraints

**Always:** Keep the immutability checks: both compare ends and the PR's base target are confirmed after the read; each page must agree on `merge_base_commit` and `base_commit`, otherwise the cause is `moved`. Keep the overlap result identical to today's for comparisons under 300 files. Reason code stays `overlap_unreadable`; only the message gains the cause. Bound every read: at most 10 pages per side (3000 files), then cause `files_cap`.

**Never:** Treat a truncated file list as complete. Change what counts as overlap, or the stale-CI refusal. Retry a `files_cap` or `not_ahead` comparison on every poll while neither head nor main tip changed.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Far past merge base | Main side compare has 302 files over two pages | Both pages read; paths merged and sorted; overlap computed; gate reaches an overlap verdict | None |
| Exactly 300 files | A page with exactly 300 files | Next page requested; an empty or short page ends it | None |
| Over the cap | Main side still full after 10 pages | Resource incomplete with cause `files_cap`; one warning naming the cause; gate message names the 3000-file compare cap; no re-read until head or main tip changes | Logged once |
| Not ahead | Compare status not `ahead` | Cause `not_ahead`, logged once, no retry until head or tip changes | Logged once |
| Moving head | PR head or main tip moves during the read, or pages disagree on the merge base | Cause `moved`; retried on the next detail pass; completes when stable | Logged once per cause change |
| Cause changes | `moved` then `files_cap` | Recorded cause updates and one new warning | None |
| Stable | Previous complete result with same head and tip | No re-read (unchanged behavior) | None |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/pull_comparison.py:18-35` -- `_compare` (page 1, `per_page=1`) and `_net_paths` (raises `ValueError` at `>= 300` files or status not `ahead`). `fetch_pull_comparison:38-85` pins `head_sha`/`main_tip`, returns `GitHubResource((), complete=False)` when refs moved. `_file_pair:88-108` runs the three compares. Add `ComparisonUnreadable(Exception)` with a `cause` string; read pages with the `page` parameter; the incomplete result carries `attributes={"unreadable": cause, "head_sha", "main_tip"}`.
- `src/plotroom/adapters/github/ci.py` -- `comparison_paths(files)`; reuse as is.
- `src/plotroom/adapters/github/details.py:764-815` -- `_refresh` handles `_READ_ERRORS` and marks incomplete without an attribute; `_mark_incomplete:730-762`. Ticket #271 (built just before this one, same PR) adds a recorded `refused` attribute, a once-per-(resource, status) warning and clearing on success; read that code first and reuse its shape for `unreadable` causes rather than adding a second mechanism. Also the `PULL_COMPARISON` call at `:480-495` and `read_gate_snapshot:216`.
- `src/plotroom/core/merge_gate.py:520-545` -- `_rule_overlap` builds the `overlap_unreadable` reason; append the cause text when `comparison.attributes` has `unreadable`.
- `src/plotroom/core/merge_overlap.py` -- `pinned_overlap`, `PULL_COMPARISON`; confirm an incomplete resource with these attributes still reads as unreadable there.
- Tests: `tests/test_github.py` (`FixtureGitHub`), `tests/test_merge_gate_rule*.py`, `tests/test_merge_controller_e2e.py`, and any file already testing `fetch_pull_comparison` (search `pull_comparison`). Keep existing assertions.

## Tasks & Acceptance

**Execution:**
- [ ] `adapters/github/pull_comparison.py` -- paginated file reads, `ComparisonUnreadable` causes, skip re-reads of deterministic failures for the same head and tip -- fixes the cap and the silent retry
- [ ] `adapters/github/details.py` -- record, log once per cause, clear on success (reusing #271's mechanism) -- makes the cause visible
- [ ] `core/merge_gate.py` -- cause in the `overlap_unreadable` message -- tells the operator why
- [ ] tests -- one per matrix row with a fixture where main is 302 files past the merge base, including a head that moves during the read and then settles

**Acceptance Criteria:**
- Given main is more than 300 changed files past the merge base, when the comparison is read, then `merge_gate` reaches an overlap verdict.
- Given a comparison that cannot be read, when the poller logs it, then the warning names the cause once and the gate message names the cause.
- Given a head that moved during the read, when the next detail pass runs, then the comparison is retried and completes.
- Given a `files_cap` failure, when polls repeat with unchanged head and main tip, then no further compare requests are made.

## Implementation Notes

## Plan Change Log

## Review Triage Log

## Design Notes

GitHub compare pages the file list in groups of 300 through `page`; `per_page` only sizes the commit list, so the existing `per_page=1` keeps responses small and stays. A page of fewer than 300 files is the last one.

## Verification

**Commands:**
- `uv run pytest tests/test_github.py tests/test_merge_gate_rule1.py tests/test_merge_gate_rule2.py tests/test_merge_controller_e2e.py` plus the new comparison tests -- expected: all pass
- `uv run ruff check src tests && uv run pyright` -- expected: clean
