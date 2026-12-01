---
title: 'The first poll of a busy repository floods the board and shows no progress (#273)'
type: bugfix
ticket: '22'
created: '2026-11-30'
status: ready-for-dev
baseline_revision: ''
route: full
route_source: auto
risk: medium
review: ''
review_source: ''
lenses_ran: []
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
- [ ] Reproduce first: a test with a multi-page fixture (hundreds of PRs) that records `item_changes` and the number of times a re-waiting client returns across the first walk; confirm it fails (many wakes) before the change -- records the cause
- [ ] `adapters/github/__init__.py`, `core/github.py`, `core/ledger.py` -- page-wise walk commits, progress cursor, cursor save rules -- freshness and progress
- [ ] `core/unit_of_work.py`, `store_sqlite/items_sql.py`, `core/ledger.py` -- deferred reconcile and quiet item changes for the first walk -- bounded wakes
- [ ] `core/github.py`, `store_sqlite/github_sql.py`, `core/snapshot.py` -- `backfill` and `as_of_is` in the snapshot -- progress and label
- [ ] `core/merge_gate.py` and its rendering -- `as_of_is` on the verdict -- label
- [ ] tests -- one per matrix row, including a crash/restart case and a provider error on page 2

**Acceptance Criteria:**
- Given a fixture repository with hundreds of PRs, when the first walk runs, then `snapshot()` shows backfill progress until it ends and not after.
- Given a client re-waiting during the first walk, when it ends, then the client woke at most twice, and `next_items` lists every open PR's items.
- Given any `snapshot()` or `merge_gate` reply, when read, then each `as_of` has an `as_of_is` label saying what it measures.
- Given a restart mid-walk, when polling resumes, then the final state equals an uninterrupted walk's state and no event is duplicated.

## Implementation Notes

## Plan Change Log

## Review Triage Log

## Design Notes

Why page-wise: pages are newest-updated first, so every page committed makes the newest PRs current. A first walk cannot claim list coverage until it ends, so its cursor is saved last. A walk that has a baseline can save the cursor when it crosses the incremental floor, which is exactly what an incremental poll would have read.

Quiet item changes: skipped change rows are safe because the one kept row has the batch's highest seq; a waiter that resumes from it has already passed the rest, and everything is readable through `snapshot`/`next_items`.

## Verification

**Commands:**
- `uv run pytest tests/test_github.py tests/test_github_fixture_acceptance.py tests/test_merge_gate_rule1.py tests/test_merge_controller_e2e.py tests/test_epic_two_acceptance.py` -- expected: all pass (plus the new tests)
- `uv run ruff check src tests && uv run pyright` -- expected: clean
