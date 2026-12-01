---
title: 'The first poll of a busy repository floods the board and shows no progress (#273)'
type: bugfix
ticket: '22'
created: '2026-11-30'
status: built
baseline_revision: 'dbdfc3065858b284d8d0eb208a5ec8b75a89b89a'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A full pull request walk (the first poll, and the periodic full reconciliation) reads every page and commits once at the end. Until then `merge_gate` answers `pr_stale` with an `as_of` frozen at an older poll, while `snapshot().github.as_of` is a different time with no label saying so, and nothing says how far the walk has got. When the first walk finally commits, the merge controller and overlap refresh raise one next item per open PR, and each item is its own change, so `wait()` and `plotroom watch` wake once per item, hundreds of times in a row.

**Approach:** Commit the walk page by page, record progress in a fetch cursor and show it in `snapshot().github`. During the first walk defer next-item changes: items are still saved, but the walk's transaction records one wake for the whole batch. Label what each `as_of` measures.

## Boundaries & Constraints

**Always:** A crash mid-walk restarts the walk from page 1; page commits are idempotent (no duplicate events). The PR list cursor (`pull_requests`) keeps its meaning: watermark, `as_of` and generation advance only when it is safe, and a first walk saves it only at the end. Rows projected page by page carry their own `as_of`. Items opened during the first walk are all visible through `snapshot()` and `next_items` afterward, with unchanged ids, ranks and context. Progress is bounded in size.

**Never:** Add a table or migration (use the existing fetch cursor store). Drop or rename the existing `as_of` fields; add sibling label fields instead. Change what the merge gate decides. Silence item changes outside the first walk's own transactions. Change the polling interval.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| First walk, many pages | Fixture repository with hundreds of PRs (several pages), some open, some merged | After each page the PRs read so far are projected; `snapshot().github.backfill` shows `pages_done`, `pages_total` (from the `last` link, else null) and `pulls_seen`; after the last page `backfill` is absent and the cursor is saved | None |
| Waiting client | A client waits and re-waits with each returned cursor through the whole first walk and its final commit | Wakes at most 2 times; every open PR's items are present in `next_items` | None |
| Later full reconciliation | Cursor exists; walk is a full one | Pages commit one by one; cursor `as_of` and watermark advance when the incremental floor is crossed, so the gate stays fresh; progress shown while walking; items are not deferred | None |
| Crash mid-walk | Process stops after some pages | Restart walks from page 1; no duplicate events; progress marker restarts | None |
| Provider error mid-walk | A later page fails | Pages already projected stay; progress marker cleared or marked failed; cursor unchanged; existing error reporting applies | Existing |
| Labels | `snapshot()` and `merge_gate` output | `snapshot().github` carries `as_of_is` naming the last completed pull request list poll; the gate verdict carries `as_of_is` naming the oldest evidence it used | None |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/__init__.py:~210-337` -- `PullRequestFetcher.fetch` collects all pages into a tuple; `GitHubPoller.poll` commits via `ledger.commit_github_pull_poll` once. Add a page generator (yield each page's `ObservedPull`s with page number and the `last` link's page when present; keep the existing `fetch` working for callers and tests), have `poll` commit per page, and save the cursor at the end (or at the floor crossing for a walk with a baseline). Reuse `_pull`, `RECONCILE_EVERY`, `POLL_OVERLAP`.
- `src/plotroom/core/github.py:128-151` -- `apply_pull_poll` (CAS on the cursor, `_project_pull` per PR, saves cursor). Split out a page apply that projects without saving the cursor; keep `apply_pull_poll` for the final or single-page commit. Add a `PULL_BACKFILL` fetch-cursor resource name and `GitHubSummary.backfill`.
- `src/plotroom/core/ledger.py:263-310` -- `commit_github_pull_poll`; add the page commit beside it with the same health and merge-refresh handling. The merge-controller refresh in `_refresh_merge_controller` (`core/ledger.py:~315`) and overlap refresh (`uow.refresh_overlaps`, `pull_overlaps_changed`) must be deferred while a first walk is running and run in the final commit.
- `src/plotroom/core/unit_of_work.py:458-495` and `src/plotroom/adapters/store_sqlite/items_sql.py:44-130` -- `save_item` always inserts an `item_changes` row. Add a quiet mode for the first walk's final transaction: items are saved, the per-item change rows are skipped except one for the highest-seq item. Waiters then see one change. Check `first_change`/`wait_for_item` (`core/ledger.py:529`) still resume correctly.
- `src/plotroom/adapters/store_sqlite/github_sql.py:194-197` -- `summary()`; read the `PULL_BACKFILL` cursor into `GitHubSummary.backfill` (watermark carries `done/total/seen`).
- `src/plotroom/core/snapshot.py:102-106` -- add `backfill` and `as_of_is` to `board["github"]`.
- `src/plotroom/core/merge_gate.py:114,683-725` -- `GateVerdict.as_of` is the minimum over its inputs; add `as_of_is` to the verdict and to its MCP rendering (find where the verdict is serialized, likely `adapters/mcp/server.py` or `core/merge_controller.py`).
- `tests/test_github.py` (`FixtureGitHub`, lifecycle and wait tests), `tests/test_merge_gate_*.py`, `tests/fakes.py:876` (builds `GitHubSummary`; keep default valid).

## Tasks & Acceptance

**Execution:**
- [x] Reproduce first: a test with a multi-page fixture (hundreds of PRs) that records `item_changes` and the number of times a re-waiting client returns across the first walk; confirm it fails (many wakes) before the change -- records the cause
- [x] `adapters/github/__init__.py`, `core/github.py`, `core/ledger.py` -- page-wise walk commits, progress cursor, cursor save rules -- freshness and progress
- [x] `core/unit_of_work.py`, `store_sqlite/items_sql.py`, `core/ledger.py` -- deferred reconcile and quiet item changes for the first walk -- bounded wakes
- [x] `core/github.py`, `store_sqlite/github_sql.py`, `core/snapshot.py` -- `backfill` and `as_of_is` in the snapshot -- progress and label
- [x] `core/merge_gate.py` and its rendering -- `as_of_is` on the verdict -- label
- [x] tests -- one per matrix row, including a crash/restart case and a provider error on page 2

**Acceptance Criteria:**
- Given a fixture repository with hundreds of PRs, when the first walk runs, then `snapshot()` shows backfill progress until it ends and not after.
- Given a client re-waiting during the first walk, when it ends, then the client woke at most twice, and `next_items` lists every open PR's items.
- Given any `snapshot()` or `merge_gate` reply, when read, then each `as_of` has an `as_of_is` label saying what it measures.
- Given a restart mid-walk, when polling resumes, then the final state equals an uninterrupted walk's state and no event is duplicated.

## Implementation Notes

**Reproduction (measured before the change).** `tests/test_github_first_walk.py` walks a fixture repository of 250 pull requests (three pages of 100, 200 open, 50 merged) on one lane's branch, so the live merge controller raises a `duplicate_pr` item and a `merge_refusal` item per open pull request (399 items). A client that re-waits with every returned cursor woke 399 times across the first poll (`wait_for_item`, resuming from each returned cursor), one per `item_changes` row. After the change the same client wakes twice, both at the final commit (the progress test asserts exactly 2). The first walk wakes an orchestrator waiter once for each role that received items in the batch, plus once for each role in any later transaction's items. For the single-lane fixture that is 2 (orchestrator and `worker:fixture`), so the bound grows with the number of lanes; it is not a constant, and the plan's "at most 2" holds only for one lane. Cause: `commit_github_pull_poll` committed once at the end and every `save_item` inserted its own `item_changes` row.

**What changed.**
- `PullRequestFetcher.pages()` yields each page (`PullPage`: rows, page number, `total` from the `last` link else None, `final`, `crossed`); `fetch()` is a wrapper over it and behaves as before. Pagination links are validated before a page is yielded, so an invalid link still commits nothing from that page.
- `GitHubPoller.poll` keeps the incremental path (a baseline with a floor) as one commit at the end. A full walk (first poll, or every `RECONCILE_EVERY`th generation) commits per page through `Ledger.commit_github_pull_page`.
- The list cursor is saved last on a first walk, and at the floor crossing on a walk with a baseline (same generation, so a crash before the end repeats the full walk; the end saves generation + 1). Later pages compare against the cursor the walk itself saved.
- Progress rides the `pull_backfill` fetch cursor (`done/total/seen` in the watermark; an empty watermark is the cleared marker). `GitHubSummary.backfill` and `snapshot().github.backfill` expose it; a provider error or a lost compare-and-swap clears it.
- First walk: a ledger-level flag is set by the first non-final page and stays set until the `pull_requests` cursor exists (the final page saved it, or another commit did and a compare-and-swap was lost); a provider error, a rate limit or a cancel does not clear it, because the board stays half projected through the retry delay, and any transaction that finds the cursor present clears a flag the cursor outlived; while it is set every transaction (a tick or a command too) skips the pull request overlap reconcile and the per-PR merge-controller reconcile, but merge observations (open-to-merged transitions) are still recorded; the final page's transaction calls `quiet_items()`, saves items without per-item change rows and `flush_item_changes()` records one row per role present in the batch (that role's highest-seq item). This refines the single-row wording of the plan: a role-filtered waiter reads only its own role's rows, so each role needs its own. For the 250-PR fixture (orchestrator and `worker:fixture`) that is two rows, so the orchestrator wakes twice at most. The post-commit merge refresh that follows a recovery from a provider error is quiet too. `Transaction.save_item` gained `record_change` and `record_item_change`; `tests/fakes.py` follows.
- Labels: `snapshot().github.as_of_is`, `GateVerdict.as_of_is` (also rendered through `asdict` by the MCP tool) and an optional `as_of_is` on the `core.merge_verdict` event, so the live and dry verdicts still match.
- Existing assertions in `tests/test_github.py` that compare the whole `github` block now include `as_of_is`.

**Known gaps (not fixed; outside the plan as written).**
- A provider error during a first walk used to reconcile the pages already projected (159 wakes measured for the 250-PR fixture). Fixed: `set_github_error` does not schedule the merge-controller refresh while the `pull_requests` cursor is still None; the final page and the recovery commit do the one reconcile. `test_a_provider_error_mid_walk_wakes_nobody_and_recovery_wakes_at_most_twice` covers it.
- During a first walk the projected rows exist without a list cursor. The gate still has no checks evidence until the details poller runs after the final commit.
- A crash mid-walk leaves the progress marker in the snapshot until the next `GitHubPoller` instance polls: its first poll clears a leftover marker before walking. The deferral flag is in memory, so a process that restarts with pages already projected from a crashed walk reconciles them in any transaction that runs before its first poll.

## Plan Change Log

## Review Triage Log

Quick lens, pass 1: 7 findings; 6 routed to patch, 1 rejected.

| Verdict | Route | Finding and action |
|---|---|---|
| high | patch | deferral covered only the walk's own transactions, so a tick or command mid-walk reconciled the half-projected board; now a ledger flag set for the whole first walk, with a tick-and-command test |
| medium | patch | merge observations on deferred pages were dropped; they are still recorded while only the per-PR reconcile waits, with a test |
| medium | patch | a crash left the `pull_backfill` marker; the first poll of each poller clears it, asserted in the restart test |
| medium | patch | the wake bound held only for one worker; the plan notes now say it scales with the roles in the batch, which is bounded by lane count |
| low | patch | the in-memory test double returned changes in list order, not seq order; fixed |
| low | patch | docs said nothing about `backfill` and `as_of_is`; added to docs/features.md |
| low | rejected | `as_of_is` is a constant label, not a computed name of the oldest input; the field labels what the timestamp measures, which is what the ticket asks |

## Design Notes

Why page-wise: pages are newest-updated first, so every page committed makes the newest PRs current. A first walk cannot claim list coverage until it ends, so its cursor is saved last. A walk that has a baseline can save the cursor when it crosses the incremental floor, which is exactly what an incremental poll would have read.

Quiet item changes: skipped change rows are safe because the one kept row has the batch's highest seq; a waiter that resumes from it has already passed the rest, and everything is readable through `snapshot`/`next_items`.

## Verification

**Commands:**
- `uv run pytest tests/test_github.py tests/test_github_fixture_acceptance.py tests/test_merge_gate_rule1.py tests/test_merge_controller_e2e.py tests/test_epic_two_acceptance.py` -- expected: all pass (plus the new tests)
- `uv run ruff check src tests && uv run pyright` -- expected: clean
