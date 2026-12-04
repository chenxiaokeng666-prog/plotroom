---
title: 'Delete kept job logs nobody can reach'
type: bugfix
ticket: '11'
created: '2026-12-03'
status: built
baseline_revision: '5ee4f35c9ab3cb3605672c7642bc17ec51afc8d5'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Kept `job_logs` resources, up to 256 KiB each, are never deleted, so the store and its backups grow without bound.

**Approach:** A sweep in the detail poll deletes a kept log once its job is on no open PR's current head and in no open red-main item, and has been so for a grace period.

## Boundaries & Constraints

**Always:** No GitHub requests. A bounded number of logs per cycle, in rotation. Grace is measured from the first sweep that finds a log unreachable, and starts over if it is reachable again. Anything the poller would download again is reachable. `ci_log`'s output and access rules do not change.

**Never:** No schema migration, no new setting, no change to what is downloaded. Log text is never loaded into Python by the sweep.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| PR head moved, PR closed or merged | unreachable past grace | deleted | none |
| Same, within grace | unreachable | kept, `ci_log` returns it to clerk and orchestrator; a worker gets `forbidden` | none |
| Log on an open PR's head | owned or not | kept | none |
| Red-main log, item open or acknowledged | job listed by the item, or its run is the item's | kept | none |
| Red-main log, item cleared | past grace | deleted | none |
| Reachable again | marked, then reopened | mark removed; a full grace follows the next loss | none |
| Many logs | more than one batch | one batch a cycle, all visited in rotation | none |
| Cooldown | no GitHub reads allowed | sweep still runs | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/__init__.py` -- `GitHubPoller.run` is the daemon's loop; it calls the detail poll only after a committed list poll.
- `src/plotroom/adapters/github/details.py` -- `GitHubDetailPoller.poll` returns early under a cooldown; `_read_job_log` saves `GitHubResource((), attributes=...)` with empty `as_of`; PR logs carry `pull_head_sha`, red-main logs `run` = `id/attempt`. Not `_refresh` (another lane).
- `src/plotroom/core/main_red.py` -- `JOB_LOGS`, `MAIN_RED`; the item's subject is the run key, its context lists `jobs[].id`; acknowledged items are `snoozed`, still active.
- `src/plotroom/core/unit_of_work.py`, `src/plotroom/ports/store.py`, `src/plotroom/adapters/store_sqlite/{github_sql,ledger_sql}.py` -- resource port; no delete exists. `github_resources` primary key is (repository, resource, scope).
- `tests/test_worker_ci.py` -- poller and ledger fixtures to reuse.

## Tasks & Acceptance

**Execution:**
- [x] `tests/test_log_retention.py` -- drive `GitHubDetailPoller.poll` first, run red on the defect; then the matrix
- [x] `src/plotroom/core/log_retention.py` -- the grace period, batch size and sweep
- [x] store port, unit of work and SQLite -- page kept logs (scope and small fields only, after a cursor, limited), mark one, delete one resource
- [x] `src/plotroom/adapters/github/__init__.py` -- run the sweep once in every cycle of `GitHubPoller.run`
- [x] `docs/tools.md` -- retention rule and grace period

**Acceptance Criteria:**
- Given a log the sweep deleted, when the next polls run, then it is not downloaded again.
- Given a sweep, when it runs, then it makes no HTTP request.

## Implementation Notes

Approval: the checkpoint's approval came from the coordinator's brief (it approved building #353), not from a separate prompt in this session. Implemented directly by the session, not a coding subagent: the investigation was already loaded.

Before the change, `test_the_poll_deletes_the_log_of_a_closed_pull_request_after_the_grace_period`, which drives only the existing poller and ledger, failed: `ci_log` still returned the log 25 hours after its PR closed.

After review, `test_the_daemon_deletes_the_log_of_a_closed_pull_request_after_the_grace_period`, which turns the daemon's own loop through a cooldown, failed with the sweep inside the detail poll and passed once the loop ran it.

## Plan Change Log

- Review pass 2 (pull request threads): rounds are bounded, a later pull request change restarts the grace, and the sweep follows the detail pass in `GitHubPoller.run`. The frozen rules stand; these meet them more closely.
- Review pass 1: the Code Map missed that the daemon calls the detail poll only after a committed list poll, so a sweep inside it never ran under a cooldown, against the matrix. Amended the Code Map and the task: the sweep runs in `GitHubPoller.run`. Avoids a sweep that stops for as long as GitHub reads do. Amended in place rather than reverted and re-derived: the change is the one call's location. KEEP the reachability rules, the rotation and the mark on `as_of`.

## Review Triage Log

Pass 2, the pull request's review threads, each checked with a test first where fixed.

| Finding | Verdict | Route | Evidence |
|---|---|---|---|
| New logs arriving during a round can keep the cursor from wrapping | medium | patch | A full batch every sweep never wrapped; a test with arrivals failed. A round now ends at the last log there was when it began. |
| A PR reopened and closed between two looks keeps the old mark | low | patch | Rejected in pass 1 as needing a hook on every reopening; the pull request row's `updated_at` covers it without one. Test failed first. |
| The sweep can delete a log the same cycle's detail pass then downloads | low | patch | The sweep ran before the detail pass raised a red main's item. It now follows it. Test failed first. A pass held under the rate floor raises no item, so a run that turns red again after a whole grace can still cost one read of its logs. |
| Each batch loads every open pull request | low | patch | Fixed with the second row: only pull requests at the batch's heads are read. |

Pass 1, quick lens, both plans in one review. This ticket's rows: high 0, medium 1, low 2, false 0, maybe-false 0.

| Finding | Verdict | Route | Evidence |
|---|---|---|---|
| The sweep does not run during a cooldown in the wired daemon | medium | bad_plan | `GitHubPoller.run` calls `after_pull` only when `poll` committed, and `poll` returns False in a cooldown. The sweep moved into the loop. |
| A log reachable again between two visits keeps its old mark | low | reject | Real only past 50 kept logs, for a PR reopened and closed again within one rotation; catching it needs a hook on every reopening. Design Notes and `docs/tools.md` state it. |
| British usage in a test name and a comment | low | patch | Reworded both. |

## Design Notes

The mark is the log row's own `as_of`, empty on every kept log today, so it needs no migration, never shows in `ci_log` (which returns `attributes`) and dies with the row. Existing logs start their grace at their first sweep after the upgrade. The scope cursor is a fetch cursor holding the round's place and its last log. A later change of a pull request at the log's head restarts the count, which covers a reopening no sweep saw; a head pushed away and back between two looks can still go unseen.

Grace: 24 hours. Batch: 50 logs a cycle.

## Verification

**Commands:**
- `uv run pytest tests/test_log_retention.py tests/test_worker_ci.py tests/test_main_red.py` -- expected: pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && uv run python tests/depcheck.py && uv run pytest` -- expected: clean
