---
title: "Overlap stays unreadable when main is far past a PR's merge base (#275)"
type: bugfix
ticket: '21'
created: '2026-11-30'
status: built
baseline_revision: 'a75e4e9dec0a538602ca5bce42684446ec609fee'
route: full
route_source: auto
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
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
- [x] `adapters/github/pull_comparison.py` -- paginated file reads, `ComparisonUnreadable` causes, skip re-reads of deterministic failures for the same head and tip -- fixes the cap and the silent retry
- [x] `adapters/github/details.py` -- record, log once per cause, clear on success (reusing #271's mechanism) -- makes the cause visible
- [x] `core/merge_gate.py` -- cause in the `overlap_unreadable` message -- tells the operator why
- [x] tests -- one per matrix row with a fixture where main is 302 files past the merge base, including a head that moves during the read and then settles

**Acceptance Criteria:**
- Given main is more than 300 changed files past the merge base, when the comparison is read, then `merge_gate` reaches an overlap verdict.
- Given a comparison that cannot be read, when the poller logs it, then the warning names the cause once and the gate message names the cause.
- Given a head that moved during the read, when the next detail pass runs, then the comparison is retried and completes.
- Given a `files_cap` failure, when polls repeat with unchanged head and main tip, then no further compare requests are made.

## Implementation Notes

- `fetch_pull_comparison` returns the incomplete resource (`unreadable`, `head_sha`, `main_tip`) instead of raising, so `read_gate_snapshot` (which calls it directly) gets the cause too. `ComparisonUnreadable(cause)` is internal to `pull_comparison.py`. The post-read ref check now returns cause `moved` instead of a bare incomplete resource.
- The compare is read once (page 1, `per_page=1`) and keeps the existing `base_commit` check (`ValueError`); a wrong `merge_base_commit` stays a plain `ValueError`, as before. There is no page loop (see the Plan Change Log). `moved` comes only from the post-read ref confirmation.
- `files_cap` is raised when the first page lists 300 or more files (a truncated list cannot be told from exactly 300); `not_ahead` when the status is not `ahead`. Both are `STANDING_CAUSES`: with an incomplete `previous` carrying the cause and the same `head_sha` and `main_tip`, no request at all is made (not even the `/pulls` and `/branches` confirmations). `moved` is never standing.
- Constants `UNREADABLE`, `COMPARISON_CAUSES` (cause text) and `recorded_unreadable()` live in `core/github_projection.py` beside `REFUSED`; `_rule_overlap` appends the cause text to every `overlap_unreadable` reason when one is recorded. A bare reason is unchanged.
- `details.py` mirrors #271: `_unreadable` (keyed by `(resource, scope)` so each PR logs its own cause) and pruned only when that comparison is read again and comes back clean (a review fix removed the per-pass set); one warning per cause change, logged after the row is written. `_mark_incomplete` writes `unreadable: None` over a stale cause, and the `_READ_ERRORS` path treats a recorded cause like a recorded refusal so a later generic failure replaces it. An incomplete result also clears a stale `refused` attribute, since incomplete attributes merge into the row.
- Existing test change (the only one): the `cap` case of `test_compare_uses_full_immutable_shas_and_refuses_incomplete_evidence` in `tests/test_branch_updates.py` asserted that a 300-file page raises `ValueError`. It now expects an incomplete result with cause `files_cap`. All other assertions are untouched.
- Review fixes: (1) `_refresh` clears a stale `unreadable` next to a stale `refused` whenever an incomplete result does not carry its own, so the early bare incomplete return cannot leave a standing cause behind. (2) `_rule_overlap` names the cause only when the comparison itself is the reason (main fresh and complete, comparison fresh) and the recorded `head_sha` and `main_tip` match the pull and the current tip. (3) The `_unreadable` log state is no longer pruned per pass; an entry goes only when that comparison is read again and comes back clean (or fails), and a cause is marked logged only after its row is written (`write` now returns whether it wrote).
- Not changed: the board's `github.unreadable` summary still lists refusals only; comparison causes appear in the gate reason and the log.
- New tests: `tests/test_pull_comparison_pages.py` (the matrix rows that still apply, plus gate and poller-level cases including a head that moves during the read and then settles). The 302-file cases assert the `files_cap` refusal; 299 files still reaches an overlap verdict.
- The `files_cap` gate text says GitHub's compare lists at most 300 changed files, that the PR's merge base is that far behind, and that updating the branch moves the merge base. `docs/features.md` says the 300-file compare limit.

## Plan Change Log

- 2026-11-30: The frozen intent's approach (read every page of a compare's files, up to a 3000-file limit, and the cap cause at 10 pages) rested on a wrong premise about GitHub's compare API. The endpoint pages the commits; the changed-files list comes back only on the first page and holds at most 300 files for the whole comparison, so later pages carry no files and a net diff past 300 files cannot be read through compare. Replaced by the alternative the ticket accepts: a first page with 300 or more files is cause `files_cap`, the gate names GitHub's 300-file compare limit and the fix (update the branch so the merge base moves), and the standing-cause rule (no re-read until head or main tip moves) is unchanged. The frozen block is not edited and still describes the page-reading approach.

## Review Triage Log

Quick lens, pass 1: 5 findings, all verified real or partly real and routed to patch.

| Verdict | Route | Finding and action |
|---|---|---|
| medium | patch | a bare incomplete result left a stale `unreadable` cause that could make a later fetch skip its read; `_refresh` now clears it as it clears a stale refusal, with a test |
| medium | patch | the gate appended a recorded cause even for another head or tip, or when main was the reason; it now names the cause only when the comparison itself is the reason and head and tip match, with tests |
| low | patch | the once-per-cause log state was pruned by passes that skipped the comparison and marked logged before the write; now it ends only on a clean re-read or a failure, and logs after the write |
| low | patch | the stale-attribute clearing in `_refresh` had no test; added, with a test that a successful read adds nothing |
| low | patch | no poller-level test that a standing cause is retried when the PR head moves; added |

## Design Notes

GitHub's compare pages its commits through `page` and `per_page`; the changed-files list rides on the first page only and holds at most 300 files for the whole comparison. `per_page=1` keeps the response small and stays. A first page with 300 or more files may be truncated (300 exactly cannot be told from more), so it is cause `files_cap`; under 300 is the complete list.

## Verification

**Commands:**
- `uv run pytest tests/test_github.py tests/test_merge_gate_rule1.py tests/test_merge_gate_rule2.py tests/test_merge_controller_e2e.py` plus the new comparison tests -- expected: all pass
- `uv run ruff check src tests && uv run pyright` -- expected: clean
