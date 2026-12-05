---
title: 'JUnit lookups on heads no pull request reads again end'
type: bugfix
ticket: '43'
created: '2026-12-05'
status: built
baseline_revision: 'd673ae3334843c1d69b1730a7d4467fc58907163'
route: full
route_source: pinned
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A check's JUnit lookup is read again only through a PR's detail read of its head. A head no tracked PR points at, and the head of a closed PR already marked done, are never picked again, so their `deferred`, `retry_deferred` and `unavailable` checks stay open for good (#419: 161 on 26 heads in a trial on a private consumer repository).

**Approach:** A third pass, after the held pass, sweeps unread heads that still have open lookups: it reads each head's checks once more on a small budget of its own, and gives whatever is still open the state `unreadable` with a cause that says its head is no longer read. Reading rather than only closing lets the usual rules judge what the report says, a flake candidate included.

## Boundaries & Constraints

**Always:**
- A head is unread only if its stored checks have a state in `JUNIT_OPEN_STATES`, no PR at it is open or lacks its done stamp (`updated_at:version`), which covers held, released, waiting and failed reads, and the poll did not target it (main, main verdict, history and PR targets).
- The sweep runs only on a full pass (`live is None`), and only when the main read (and the CI workflow read, when configured) succeeded.
- Requests the sweep adds a poll are bounded and documented: at most 4 heads, a `JUnitBudget()` of its own, and no further head once it has made `MAX_HELD_REQUESTS` requests.
- Selecting heads does not scan every stored check row each poll.
- A visit spends one of a head's 3 attempts when its read failed, or when it was the pass's first read (a full budget) and left a check waiting for a lookup. Other visits that leave a check waiting spend nothing, so the head comes first next poll.
- A head whose read completes with no check waiting for a lookup is closed at once; one that spends its 3rd attempt is closed too.
- Closing re-checks, inside its transaction, that no PR reads the head. The closed state is not carried (`junit_final` unset): a head that is read again later looks the report up afresh.
- Attempts survive a restart.

**Never:**
- Change which heads open, held, terminal or main reads pick, or their budgets or requests.
- Extend the merged-PR hold to closed PRs.
- Change ticket 29's files or `tickets.py`.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Trial shape | 21 PR-less heads with 141 open checks, 5 closed PRs marked done with 20 | all closed or settled within 7 polls when each head's runs fit the budget; 0 open | none |
| Completed run, no report | unread head | `no_report` from the read | none |
| Still open after a full read | e.g. `unavailable`, or `pending` | `unreadable`, `junit_failure` = "not read again: no pull request reads this head any longer" | prior failures closed the same way |
| Check list read fails (404, 422, 5xx) | unread head | 3 attempts, then closed with the same cause | rate limit spends nothing |
| Head read again | a PR opens or returns to it before closing | not closed | |
| Open PR, held PR or main-window head | open lookups | no read added | |
| Restart mid-sweep | 2 attempts spent | the 3rd closes | |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/store_sqlite/migrations/versions/0030_*.py` -- new partial index on `github_resources (repository, scope)` for `resource = 'checks'` rows whose `records` hold an open `junit_state` (`instr(records, '"junit_state": "deferred"') > 0 OR ...` for each state in `JUNIT_OPEN_STATES`; records are written by `json.dumps` with default separators). See `0022_search_records.py` for a partial index, `0029` for the latest revision.
- `src/plotroom/adapters/store_sqlite/github_sql.py` -- `_DETAIL_TARGETS`, `HELD_JUNIT_TARGETS`: add an unread-heads query that repeats the index's WHERE terms (so SQLite uses it), excludes heads with any PR that is open or whose `pull_details/<n>` mark is not `updated_at:version`, excludes the poll's heads (`json_each`), orders by the head's attempt cursor `as_of` (never visited first) and limits to 4.
- `src/plotroom/ports/store.py`, `adapters/store_sqlite/store.py`, `core/ledger.py`, `tests/fakes.py` -- plumb it (as `github_held_pull_targets` was).
- `src/plotroom/core/github.py` -- constants: heads per poll (4), attempts (3), cursor prefix (`unread_head/`).
- `src/plotroom/adapters/github/details.py` -- `_poll_resources` (after `_drain_held_merges`; `main`, `main_ci`, `targets`, `live`), `_drain_held_merges` as the model (`_refresh(CHECKS, sha, fetch_checks(... junit_cooldowns=False, now=...))`, `pulls=()`), `_awaits_lookup`, `_leave_unread` (extract its closing of records and `prior_failures` and share it; keep its behavior). Attempts in a fetch cursor (`generation`), reset when the head is closed. One info line a poll while any head is selected: selected, read, closed (with checks), left.
- `src/plotroom/adapters/github/ci.py` -- no change expected: a stored `unreadable` without `junit_final` is looked up afresh (verify with a test).
- `tests/test_junit_drain.py` -- reuse `Backlog`, `running` (tests/test_merge_sha_backfill.py), `FixedClock`. `test_migrations.py` has `_migrations_at` if the migration needs a test.
- `docs/features.md` -- the polling-pass summary (near "up to two terminal PRs"), the JUnit evidence section, the merged-PR paragraph.

## Tasks & Acceptance

**Execution:**
- [x] `tests/test_junit_drain.py` -- failing tests through `poll()` on SQLite for every matrix row; the trial-shape test counts every request a poll and checks the bound; the criterion-3 test compares the poll's requests with the sweep disabled and enabled for open, held and main-window heads; a test that the selection query uses the index (`EXPLAIN QUERY PLAN`).
- [x] migration, store, ports, ledger, fakes -- the selection.
- [x] `details.py`, `core/github.py` -- the sweep.
- [x] `docs/features.md` -- the case and the bound.

**Acceptance Criteria:**
- Given unread heads with open lookups, when the daemon polls, then within a bounded number of polls every such check is settled or `unreadable` with the cause, and none counts as open.
- Given closed or merged PRs marked done with open lookups on their heads, when the daemon polls, then the same holds.
- Given an open PR's or held merged PR's head, when the daemon polls, then the sweep reads nothing of it.
- Given the trial's 26 heads, then the sweep adds at most 4 heads and under 100 requests plus one head's a poll.

## Implementation Notes

- The selection is pinned with `INDEXED BY github_checks_open_junit`: without it SQLite picks the primary key's autoindex (checked with `EXPLAIN QUERY PLAN`), which visits every check row.
- `github_fetch_cursors` requires `generation > 0`, so an unread head's cursor holds its spent attempts as `generation - 1`; closing resets it to generation 1.
- The sweep also starts no head once its JUnit budget is exhausted or the rate budget is holding, as the held pass does: a later read with nothing left could seldom end a lookup and would spend no attempt.
- Closing drops the open check's wait and cooldown keys, so a later read looks the report up afresh. `ci.py` is unchanged. Its `_keep_failure_cause` can carry the "not read again" cause on a re-read head until that check's lookup runs.

## Plan Change Log

- 2026-12-05, review: the sweep also excludes every head the poll's main or main CI resource lists in any record, whatever the run's status; a former tip whose runs were all in progress was closed with a false cause.
- 2026-12-05, review: the sweep passes the passed checks whose stored lookup is open as `recovery_check_ids`; without them their `junit_state` was dropped with no lookup and no cause.
- 2026-12-05, review: a visit that leaves a check waiting and spends nothing now marks the head's cursor `next`, which the selection orders first (SQL and fake); unrecorded, it could sort behind a never-visited head. Attempts are encoded as `generation - 1`, replacing the `closed` watermark.
- 2026-12-05, review: `docs/features.md` says a check that already holds its report re-reads its annotations on each later sweep visit.

- 2026-12-05 (PR review, three findings): (1) the sweep excludes only the targeted heads and the
  heads of listed main or CI runs still in progress; a completed run listed outside the read
  window kept its head's lookups open for good. This narrows the earlier "listed in any record"
  exclusion, and the closed state is not carried, so a head that re-enters the window is looked up
  afresh. (2) A lookup open only among the head's kept failures selects the head too: the partial
  index and the query cover `attributes`, and the close counts those checks. This widens the
  frozen "stored checks" to the failures kept with them. (3) The unread test is a `NOT EXISTS` per
  candidate head, with an index on pull requests by head in the same migration. Tests:
  `test_a_completed_run_still_listed_outside_the_check_window_is_swept`,
  `test_a_lookup_open_only_in_the_kept_failures_is_ended`, the history case of
  `test_the_unread_selection`, and the plan assertion in
  `test_selecting_unread_heads_reads_only_the_rows_with_open_lookups`; each failed first.

## Review Triage Log

Pass 1 (quick lens): 1 medium, 5 low, 0 false, 0 maybe-false.

| Finding | Verdict | Route | Evidence / action |
|---|---|---|---|
| A former main tip with runs in progress is swept and closed | low | patch | Real: targets hold only completed runs' heads. Every head the main reads list is excluded. |
| A passed check's open lookup vanishes without a read or a cause | medium | patch | Real: no recovery IDs were passed. Open passes are now read, or closed with the cause. |
| The carried close cause blocks sibling-job reuse on a head read again | low | reject | Real but only when a PR returns to a closed head, where it costs one own job read; the fix adds a guard in two places. |
| A head left waiting can sort behind newly unread heads | low | patch | Real: it is now marked and ordered first. |
| A rate limit skips the sweep's info line | low | reject | The held pass behaves the same, and a rate limit is reported by the poll. |
| The docs omit annotation re-reads of checks that hold a report | low | patch | Corrected. |

## Design Notes

**Own budget, not the held pass's:** sharing would let a steady stream of held merges starve the sweep. The cost is a second small bound, stated in the docs.

**A partial index rather than paging:** it holds only the rows with open lookups, so selection costs what is open, not what is stored.

## Verification

**Commands:**
- `uv run pytest -n auto` -- expected: all pass
- `uv run ruff check . && uv run ruff format --check .` -- expected: clean
- `uv run pyright` -- expected: 0 errors
- `uv run python tests/depcheck.py` -- expected: ok
