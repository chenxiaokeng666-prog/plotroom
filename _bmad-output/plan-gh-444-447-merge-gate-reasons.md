---
title: 'Name why the merge gate cannot judge checks or overlap yet'
type: bugfix
ticket: ''
created: '2026-12-10'
status: built
baseline_revision: '46f9e0a860fec6a8dbc570937041a34566b70549'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md', '_bmad-output/backlog/bug-a-new-heads-merge-verdict-says-the-checks-could-not-be-read-before-they-are-read.md', '_bmad-output/backlog/bug-overlap-unreadable-names-no-cause-when-the-comparison-is-not-read-yet-or-its-read-failed.md', '_bmad-output/backlog/bug-a-pr-with-300-or-more-changed-files-never-passes-the-overlap-rule.md', '_bmad-output/backlog/bug-a-failed-check-run-read-logs-only-its-error-class.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Backlog 51 to 54 (#444 to #447), from a trial of 0.7.0 on a private consumer repository. The gate reports
evidence that is simply not read yet as a read failure (`checks_unreadable`, bare `overlap_unreadable`), drops the
recorded cause of a failed or refused read, logs a failed check-run read as only "error ValueError", and refuses a PR
that itself changes 300 or more files for good, telling it to update the branch.

**Approach:** Two new waiting codes, `checks_not_read` and `overlap_not_compared`, that the controller treats as quiet
gaps; every `checks_unreadable` and `overlap_unreadable` names its cause. The failed-read cause gains where it was raised
and, for Plotroom's own fixed messages, the message. The overlap read lists a large PR's own files from the pull request
files endpoint. Built in one `fix:` PR, as the coordinator asked; the owner approved filing and building on 2026-12-10
("Yes, file and build").

## Boundaries & Constraints

**Always:** no reason or log quotes provider text; a head with no check evidence is never `MERGE`; a comparison not read
for the current head and tip is never "no overlap"; a truncated file list is never complete; refusal exit class stays 2;
recorded causes (`not_ahead`, `moved`, a default-branch-side `files_cap`) read as today.

**Never:** change what counts as overlap, the stale-CI refusal or `allow-overlap`; prioritize new heads in the detail
rotation (51's open question, left out); retry a page shift within one poll.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| New head | no checks row for the head | `checks_not_read`, short SHA; no item opened | open item for the head keeps its reason |
| Checks failing | incomplete row, streak on 2+ polls | `checks_unreadable` "could not read the checks: the check runs read has failed since T" | refusal still reads "credential cannot read" |
| Comparison behind | stored for older tip/head, PR updated, stale, none | `overlap_not_compared` naming head and tip | quiet like `checks_not_read` |
| Comparison failing | streak or refusal on the row | `overlap_unreadable` naming the failed read or the HTTP status | checked before the SHA pins |
| Head repo gone, main read incomplete, row incomplete with no cause | as named | `overlap_unreadable` with that cause | no bare text left |
| 300 to 3,000 PR files | PR-side compare capped, main side not | verdict from the PR file list | count and commits must match, else failed read |
| Over 3,000 PR files | `changed_files` > 3,000 | `overlap_unreadable`, new cause naming the PR's size | standing until head or tip moves |
| Check-run page shift | run created between page reads | "GitHub pages shifted during the read" with raise site | next poll reads again |
| Malformed check run | bad `completed_at` | log names file:line, never the value | |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/merge_gate.py` -- `_rule_checks`, `_unreadable_message`, `_rule_overlap` (+ new `_uncompared_reason`); new `CHECKS_NOT_READ`, `OVERLAP_NOT_COMPARED`.
- `src/plotroom/core/merge_controller.py` -- `_NOT_READ` joins `_transient_gap`, `_was_gap` and the quiet clear in `_refusal_item`.
- `src/plotroom/core/github_projection.py` -- `read_failure_reason`; `COMPARISON_CAUSES["pull_files_cap"]`; comparison refusal label.
- `src/plotroom/adapters/github/pull_comparison.py` -- `_file_pair`: main side first; PR-side `files_cap` falls back to `/pulls/n/files`; `pull_files_cap` standing.
- `src/plotroom/adapters/github/details.py` -- `_cause`/`_described`: raise site and fixed message.
- `src/plotroom/adapters/github/read.py` -- fixed-message `ValueError` subclass for the shape helpers; `GitHubPagesShifted`.
- `src/plotroom/adapters/github/ci.py` -- `fetch_checks` pages with `verify_boundaries`; its own raises use the fixed-message class.
- `scripts/github_fixture_observer.py` -- the evidence-gap set gains the two codes.
- `docs/features.md`, `docs/running.md` -- the new codes and the richer log line.

## Tasks & Acceptance

**Execution:**
- [x] gate and controller (51, 52) with tests through `evaluate_gate` and the refusal-item fixture
- [x] PR file list fallback (54) with fixture tests at 300, 3,000 and 3,001 files and a both-sides cap
- [x] failure cause (53) with a page-shift test and a malformed-run test
- [x] docs and the observer's gap set

**Acceptance Criteria:** each ticket's criteria, as written in its file.

## Implementation Notes

- Implemented in the planning session, not a fresh subagent: half the gate change and the design checks were already
  in that session's context.
- 51: `checks_not_read` only when no checks row exists for the head. An incomplete row with one failure, a rate limit or
  a row the rule cannot bucket stays `checks_unreadable` "could not read the checks"; from the second failing poll the
  detail adds "the check runs read has failed since T". Only `since`, never `last_seen`, so the detail is stable.
- 52: refusal and failing streak are checked before the SHA pins, since a failed read merges into the row and keeps the
  last good read's pins. Stale main and tips that disagree are `overlap_not_compared`; an incomplete main read, a gone
  head repository, an incomplete row with no cause and a malformed stored comparison are `overlap_unreadable` with that
  cause. `test_main_read_failing.py` and two `test_pull_comparison_pages.py` gate tests changed on purpose.
- 54: the default branch's side is compared first, so a cap there stays `files_cap` and no PR file list is read. The PR
  file list counts only with the same head, the same commit count as the compare from our merge base, every capped
  compare path, and `changed_files` rows; a mismatch is `moved` (read again). Over 3,000 is the standing cause
  `pull_files_cap`. The list is paged with `verify_boundaries`. A pinned live recheck (`confirm_gate`, 20 s) after a tip
  move may not finish 30 pages; it then falls back to the stored verdict, as any failed recheck does.
- 53: a duplicate check ID across the newest-first listing is a page shift and raises `GitHubPagesShifted` (left to
  the next poll). `verify_boundaries` was tried and dropped in review: it compares whole rows, so a run that only
  changes status during CI would fail the read. `_cause` adds `raised_at` (innermost Plotroom frame, plus its caller when
  that frame is in `read.py`) for non-HTTP errors and `said` for `GitHubShapeError` / `GitHubReplyError`, whose messages
  are literals by contract. `read.py`'s literal raises and the check-run read's own raises use those classes; both
  subclass what they replaced, so every existing handler still catches them.
- Red first: every new test failed on `46f9e0a`'s `src/` (41 failures), and passes on the change.

## Plan Change Log

## Review Triage Log

Pass 1 (quick lens): high 1, medium 1, low 5, false 0, maybe-false 0. All routed to patch.

| Verdict | Finding | Evidence and action |
|---|---|---|
| high | `verify_boundaries` on check runs fails reads while CI updates runs in place | `pages()` compares raw rows; confirmed by a test serving a run whose status changes per read, which fails with it on. Dropped it; the duplicate-ID check raises `GitHubPagesShifted`. |
| medium | stale-comparison check ran before refusal and streak | Real: a refused or failing row older than the window read as `overlap_not_compared`. Freshness now applies to complete comparisons only; test added. |
| low | `pull_files_cap` decided before the commit-count check | Real: could record a standing cause from another merge base. Reordered. |
| low | stored `branch` not checked in `_uncompared_reason` | Real for a renamed default branch on one SHA. Now `overlap_not_compared`; test case added. |
| low | no gate-level test for a 300-file PR (54 AC1) | Added a rig test through `merge_gate` for overlap and no overlap. |
| low | features.md said one request per 100 files | Boundary checks make it about two; corrected. |
| low | running.md parenthetical outdated | Rewritten for `raised_at` on every non-HTTP error. |

## Design Notes

`overlap_not_compared` is quiet in the controller, which 52 does not ask for: today an unread comparison opens an item,
and because the detail names the tip, an item would re-report for every open PR on every tip move.

## Verification

**Commands:**
- `uv run pytest -n auto` -- expected: all pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && uv run python tests/depcheck.py` -- expected: clean
