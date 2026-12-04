---
title: 'Judge canceled main runs, and report a main read that keeps failing'
type: bugfix
ticket: ''
created: '2026-12-03'
status: built
baseline_revision: '5ee4f35c9ab3cb3605672c7642bc17ec51afc8d5'
route: full
route_source: auto
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** GitHub issues #366 and #365 (backlog tickets 14 and 13, from a trial on 0.3.1). A canceled `main` CI run holding failed jobs is skipped, so `main` reads green from an older commit. A `main_runs` read that keeps failing logs one causeless warning and silently blocks every merge with `overlap_unreadable`.

**Approach:** #366 first: judge canceled runs of the tip commit. #365: record, log and surface a read that keeps failing. Both ship in one PR (approved by the delegating brief, which carries mgd43b's go-ahead).

## Boundaries & Constraints

**Always:** Meet every acceptance criterion in both ticket files. Canceled runs of older commits stay ignored. `main_ci` and `main_runs` report separately. Logs carry no secrets and no provider payload. Refusal reasons stay stable across cycles (they key events and items).

**Never:** Change `GateVerdict`, `evaluate_gate`, `core/ledger.py`, `core/lanes.py`, `core/checklists.py`, `core/log_keeper.py` or store retention (other lanes). No closing keywords.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Canceled tip run, failed job | not a known flake | `red`; red-main item; logs kept | jobs unreadable: `unreadable` |
| Canceled tip runs only, older green | no unproven failed job | `none`, "tip has no completed CI verdict"; `main_unverified` item; open red-main items left alone | |
| Same, older red | | stays `red` (fix label still works), detail names the unverified tip; `main_unverified` item | |
| Canceled tip run, older tip success | no failed job | `green` | |
| Tip success, older canceled with failures | superseded | `green`; no jobs request | |
| Read fails once | 5xx / timeout / parse error | row stores `since`, `last_seen`, class, status, endpoint; one warning with cause | |
| Read keeps failing | later cycles | `last_seen` and `as_of` move, `since` stays; warning again after 10 minutes | |
| Failing on a second cycle | `since != last_seen` | board lists `main_runs`/`main_ci`; verdict names the read and `since` | |
| Read recovers or is refused | | failure record cleared | refusal reports as today |
| Rate limited mid-streak | | record kept | |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/merge_gate.py` -- `MainVerdict`, `failed_main_jobs`, `determine_main_verdict`, `_rule_main`, `_rule_overlap`
- `src/plotroom/adapters/github/ci.py` -- `fetch_main_ci` skips jobs of canceled runs
- `src/plotroom/core/main_red.py` -- `report_red_main`, item kinds; `core/catalog.py` registers them
- `src/plotroom/adapters/github/details.py` -- `_refresh`, `_mark_incomplete`, `_log_refusal` (pattern to follow)
- `src/plotroom/adapters/github/__init__.py`, `read.py` -- error classes; 5xx/404/other carry no status or endpoint
- `src/plotroom/core/github_projection.py` -- resource attributes (`REFUSED`, `UNREADABLE`); `apply_resource` merges attributes on incomplete results
- `src/plotroom/core/github.py` `GitHubSummary`, `adapters/store_sqlite/github_sql.py` `summary`, `core/snapshot.py` `render_snapshot` -- the board
- Tests: `tests/test_merge_gate_main.py`, `tests/test_main_red.py`, `tests/test_github_refusal.py` (log assertions)

## Tasks & Acceptance

**Execution:**
- [x] `ci.py` -- read jobs of a `cancelled` run only when its head is the tip -- evidence for #366
- [x] `merge_gate.py` -- judge canceled tip runs per the matrix; unfinished jobs of a canceled run do not hide its failed ones; `MainVerdict` carries the unverified tip run
- [x] `main_red.py`, `catalog.py` -- state-backed `main_unverified` item with stable context
- [x] `github/__init__.py`, `read.py` -- `status` and `endpoint` on HTTP read errors
- [x] `github_projection.py`, `details.py` -- failure record on the row (also commit statuses), cause in the log, 10-minute repeat, recovery cleared
- [x] `merge_gate.py`, `github.py`, `github_sql.py`, `snapshot.py` -- verdict reason and board name the failing main read
- [x] `tests/` -- cover the matrix; update the two tests that assert the #366 defect
- [x] `docs/features.md`, `docs/tools.md` (canceled runs), `docs/running.md` (failing reads)

**Acceptance Criteria:**
- Given the two tickets' criteria, when the new tests run against the baseline code, then they fail; against the change, they pass.

## Implementation Notes

- A tip run "finished some other way" means a failure with at least one failed job, all proven flakes. A tip failure that lists no failed job (only canceled ones) proves nothing, so a canceled tip run beside it still leaves the tip unverified; this is what makes the planned `cancelled`/`skipped` case change.
- HTTP read errors got a shared base, `GitHubHTTPError`, which `GitHubRefused`, `GitHubServerError` and `GitHubNotFound` extend; any other non-200 raises it directly.
- Every failing cycle now rewrites every projection row that goes through `_refresh`, not only the issue tree and Kodus rows.
- The board list is a new `GitHubSummary.failing` field (`snapshot().github.failing`). Entries age out on the same 15-minute cutoff as refusals.
- The issue comment and ask comment history warnings, which keep no row, now name the cause too.
- `IssueRelationshipReadError` is raised only for a rate limit, so that branch is unchanged.
- The repeat applies to every projection row, including `kodus_review`, whose normal not-yet-reviewed state is a read error: each such open PR now warns every 10 minutes.
- Verification: format, lint and type checks clean. One full run: 2606 passed, 1 failed (the e2e test in the change log). After that test's update and a spelling-only pass over new prose and names, the six affected test files passed (171); the full suite was not run again. The new and changed tests against a copy of the baseline source: 36 failed, 80 passed (the passes cover unchanged behavior).
- After the first hand-back, and again after review, the orchestrating session applied patches itself (time limit): failing-read wording per resource, `main_no_verdict` and `main_red` naming a failing `main_runs`, failing reads listed ahead of lanes and items, and the review patches below. The repeat for `kodus_review` now applies only to transport and HTTP failures, replacing the note above.
- Final verification on the rebased tree: format, lint and types clean; one full `uv run pytest`: 2611 passed.

## Plan Change Log

- `test_red_main_holds_except_fix_and_main_flake_does_not_freeze` in `test_merge_controller_e2e.py`, not named in this plan, failed in the full run: it expected `MERGE` from an older green while the tip's only run was canceled. It now expects `main_no_verdict`, then `MERGE` once a tip run succeeds.
- The 30-canceled-runs window case in `test_merge_gate_main.py` also had its canceled runs on the tip, so its expected detail changed; a copy with older-commit canceled runs keeps the original window assertion.

## Review Triage Log

Pass 1, quick lens: high 0, medium 4, low 9, false 0, maybe-false 0. Deferred rows go to the coordinator for the ticket tree.

| # | Finding | Verdict | Route | Evidence / action |
|---|---------|---------|-------|-------------------|
| 1 | `merge_gate` `as_of` stays old during a `main_runs` outage | low | defer | Pre-existing: the comparison is not re-read without the run list, and `as_of` is documented as the oldest observation used. `evaluate_gate` belongs to another lane. |
| 2 | A failed re-read of a cut-off canceled run drops known failures | medium | patch | The kept job list now serves when the re-read fails; test added. |
| 3 | A jobs read that keeps failing is silent | medium | defer | Pre-existing swallow in `fetch_main_ci` for failed runs; canceled tip runs now share it. |
| 4 | A `main_red` refusal did not name a failing `main_runs` | medium | patch | Reason names it; test added. |
| 5 | A tight board could omit one of two failing reads | low | patch | Names first, reasons where they fit; test extended. |
| 6 | Lane reservation one byte short at offsets 9 and 99 | low | reject | The same one-byte boundary exists without the entries. |
| 7 | A canceled run's failures stop counting once a newer commit is the tip | medium | defer | The intent keeps older cancellations ignored; documented. |
| 8 | A tip `failure` with no failed job still reads green from an older commit | medium | defer | Unchanged from the baseline. |
| 9 | Non-HTTP `GitHubUnavailable` logs only its class | low | reject | The criterion asks for the class; adding the message is new surface. |
| 10 | Deployment and pull list warnings unchanged | low | defer | Not the projection refresh the ticket names. |
| 11 | A pending Kodus review warned every 10 minutes | low | patch | Said once per streak, as before; test added. |
| 12 | `docs/tools.md` insertion broke the next sentence | low | patch | Moved to its own paragraph. |
| 13 | No passing full run recorded | low | reject | Fix is a plan edit; the full run is recorded above. |
| 14 | British spelling in the plan | low | patch | Spelling only; GitHub's literal keeps its own. |

Pass 2, review threads on the pull request: medium 2, low 1.

| # | Finding | Verdict | Route | Evidence / action |
|---|---------|---------|-------|-------------------|
| 15 | A cut-off run's job list was re-read every poll | medium | patch | Read again at once, then every fifth poll, serving the kept list between; test added. |
| 16 | A rate-limited poll kept an old failure on the board | medium | patch | The board cutoff is on the failure's `last_seen`; test added. |
| 17 | An earlier success of the tip behind another commit's run is not read | low | defer | Needs a branch returning to a built commit; fails closed and a rerun resolves it. Reading past the first success adds requests and new ways for the read to fail. |

## Design Notes

"Longer than one poll interval" is `since != last_seen`: the read failed again on a later cycle. It needs no interval in core, and a single transient failure changes no refusal text.

- #366: keep verdict kind `none` (every consumer already refuses on it) and add a `MainVerdict` field for the tip's canceled run. A tip run that finished some other way (a flake-only failure) keeps today's behavior; `skipped` runs say nothing either way. A canceled run whose jobs were cut off mid-way is re-read while any job is unfinished.
- The `main_unverified` item context holds only repository, branch, run, attempt and head SHA: `raise_item` reopens a snoozed item when context changes.
- Two existing tests encode the #366 defect and change on purpose: the `cancelled`/`skipped`/`success OTHER_SHA` cases in `test_merge_gate_main.py` whose canceled runs are on the tip, and the canceled-run half of `test_green_clears_the_item_and_flakes_and_canceled_runs_do_not_report`.
- #365: compare `since` from the row read in the write transaction. Verdict text holds resource and `since` only, never `last_seen`, class or status (they change). The log holds class, and for HTTP errors status and URL path; no `str(exc)` for httpx or parse errors, no `exc_info`. Keep the in-memory last-logged map keyed by (resource, scope), on `self.clock`.
- The board entry is filled in `github_sql.summary` for `main_runs` and `main_ci` only, rendered like `unreadable` within the token budget; no change to `ledger.py`.
- Prove logs-kept for a canceled run through the poller harness in `test_main_red.py`, and with a fetch test that the jobs endpoint is hit for a canceled tip run and not for a canceled older one.

## Verification

This machine is shared with a live trial: never stop or restart a running plotroom daemon, never read or modify `~/.config/plotroom`, run one test suite at a time, never rerun a failing test to get green (report it), make no GitHub API calls, and do not commit or push. Public repository: invented names only in tests and docs; American English.

**Commands:**
- `uv run ruff format --check . && uv run ruff check . && uv run pyright` -- expected: clean
- `uv run pytest` -- expected: pass, run once
