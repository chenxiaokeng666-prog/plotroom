---
title: 'Held merged PRs drain their open JUnit reads in a bounded number of polls'
type: bugfix
ticket: '42'
created: '2026-12-05'
status: built
baseline_revision: '51d01e9ef6c7837d6498638d6b5f45c42979d94e'
route: full
route_source: pinned
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Live on 0.5.0 (#414, comment 7444318634), the whole-run shortcut works, but the backlog does not drain. Only `TERMINAL_PULL_DETAIL_BUDGET` (2) merged PRs are re-read a poll, each with a full detail read. That leaves 53 held PRs needing about 27 polls for one more read each, and cooldowns skip reads on top of that. One run that GitHub left `queued` after 46 attempts holds 183 open checks. It never completes, so the whole-run answer never applies, and its PR runs into the 30-pass give-up unread.

**Approach:**
- Held merged PRs (`waiting-for-junit:`) get their own selection and their own JUnit budget, and they are read checks-only.
- A held head is visited only while that budget has a lookup left, so every pass it spends had a turn.
- A check that completed before its run's latest attempt began belongs to an attempt that has ended. One artifact listing answers it, even when the run is not complete.
- A check in a live attempt that has not completed 6 hours after the attempt began gets a final state with a cause.

## Boundaries & Constraints

**Always:**
- GitHub requests a poll stay bounded, and the docs state the new bound.
- The 2 terminal slots keep serving new merges and closes first.
- A PR released from its hold gets one full detail read before it is stamped.
- The stall is decided once per run (one charged lookup), and logged once per run per poll.
- A missing or malformed timestamp means "not ended" and "not stalled".

**Never:**
- Rerun CI jobs, or change ticket 42's frozen intent.
- Change `MAX_JUNIT_WAITS` or the open-PR budgets.
- Fix #384's projection of main's attempts. It stays for #384.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Trial shape | 65 held PRs, 549 open lookups, one queued run with 183 checks and no report, 300 s polls | Every check final within about 9 polls; no "left the poll" warning; requests a poll at or under the stated bound | none |
| Ended attempt, run not complete, no report in the run | check `completed_at` < run `run_started_at` | `no_report` from one run read and one artifact listing for the whole run | none |
| Ended attempt, run holds reports | same | per-check path as today | as today |
| Live attempt past the limit | check at or after `run_started_at`, run not completed, `run_started_at` older than 6 h | `unreadable`, `junit_final` names the run, its status and its start | final, carried |
| Live attempt within the limit | same, younger | `pending` as today | none |
| Budget spent | held heads left after 8 lookups | not visited; no pass spent; first in line next poll | none |
| Head shared with an open PR | held PR on a head already read this poll | attempt recorded from that read, no second read | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/github.py` -- `TERMINAL_PULL_DETAIL_BUDGET`, `JUNIT_WAIT`; add `HELD_JUNIT_PULL_BUDGET`.
- `src/plotroom/adapters/store_sqlite/github_sql.py` -- `TERMINAL_DETAIL_TARGETS` (exclude `JUNIT_WAIT`); new `HELD_JUNIT_TARGETS` and `github_held_pull_targets`.
- `src/plotroom/ports/store.py`, `adapters/store_sqlite/store.py`, `core/ledger.py`, `tests/fakes.py` -- plumb `github_held_pull_targets`.
- `src/plotroom/adapters/github/details.py` -- `_poll_resources` (main loop, `checks` dict, JUnit log line), `_record_pull_attempt`, `_held_merged_mark`; new `_drain_held_merges`.
- `src/plotroom/adapters/github/ci.py` -- `fetch_checks` (new `now`, `junit_cooldowns`), `_read_junit` (cooldown blocks; JUnitFinal branch; `_say_failure`).
- `src/plotroom/adapters/github/junit.py` -- `JUnitReader.__init__` (`now`), `_run_artifacts`, `evidence` (ended shortcut, stall); new `JUnitRunStalled(JUnitFinal)`, `STALLED_RUN_HOURS = 6`.
- `tests/test_merged_junit_reads.py`, `tests/test_github_junit.py` -- update target expectations; `tests/test_junit_drain.py` -- trial shape through the poller.
- `docs/running.md` or `docs/features.md` -- the held drain bound and the stall limit.
- Reuse: `tests/test_junit_drain.py::Backlog` (extend it so check-run and annotation reads are counted too; serve `run_started_at`), `tests/test_merge_sha_backfill.py::running` for a SQLite ledger, and `FixedClock` stepped by 300 s. Seed merged PRs with `merge_commit_sha`/`merged_at` set so the merge-SHA backfill reads nothing, and a `pull_details/<n>` cursor at `waiting-for-junit:8`. Unrelated reads (main, issues, threads) may answer 404; count them apart.
- `evidence()` sees only `fields`: pass the check's `details["completed_at"]` (epoch seconds) in as a keyword. `run_started_at` is ISO 8601 with `Z`.
- Avoid 183 warnings: `_say_failure` logs a `JUnitRunStalled` cause once per reader (one poll), keyed by the cause text.
- The held pass skips the miss and unavailable cooldowns in `_read_junit` (held visits are already rationed), but still marks `previously_attempted`.
- Never run `UV_PYTHON=3.15 uv run` or a plain `uv run` while a full suite runs in this worktree: either recreates `.venv`. Use `.venv/bin/python -m pytest` for runs.

## Tasks & Acceptance

**Execution:**
- [x] `tests/test_junit_drain.py` -- trial-shape test through `GitHubDetailPoller.poll` with a SQLite ledger, counting every request a poll. It must fail on the baseline.
- [x] `tests/test_github_junit.py` -- tests for the ended-attempt shortcut, the stall, the within-limit case and the once-per-run log.
- [x] store files above -- held target query; terminal query excludes held PRs.
- [x] `details.py` -- held pass with its own `JUnitBudget`: checks-only, stops when the budget is spent, reuses heads read this poll. On release, store an empty mark so a terminal slot reads the PR in full. Log one line a poll while PRs are held.
- [x] `ci.py`/`junit.py` -- `now` plumbing, the ended shortcut, the stall, and no cooldowns on held reads.
- [x] docs -- the bound and the limit.

**Acceptance Criteria:**
- Given 65 held PRs as in the trial, when the poller runs at 300 s, then every open read is final before any PR reaches 30 passes, and requests a poll stay within the documented bound.
- Given a run stuck queued whose checks all ended before its latest attempt, when one held visit reads it, then all its checks reach `no_report` with one charged lookup.
- Given a live attempt past 6 hours, when it is read, then its checks are `unreadable` with a cause, logged once.

## Implementation Notes

- Held pass (`GitHubDetailPoller._drain_held_merges`) runs last in a full pass (`live is None`), after
  Kodus reviews, so the work no verdict waits for goes last. It reuses every head the main loop
  attempted this poll (`read`, including failed reads), and a held PR whose head is not reached
  gets no cursor write at all. Its log line starts "Held merged PRs this poll", apart from the
  main loop's "JUnit lookups this poll".
- `fetch_checks` now passes `now` (the poll's clock) on both the main loop and the held pass, so
  the stall applies to open PRs' checks too. The ended rule also requires `run_attempt > 1`
  (a first attempt has no earlier one); missing or malformed times mean "not ended" and
  "not stalled". The stall also needs the check's own `completed_at`, at or after
  `run_started_at` (the matrix's "check at or after"). The stall cause carries only run id, status (a short lowercase word, else
  "not completed") and start, so the once-per-run log and the carried final hold.
- Added scope from the coordinator (2026-12-05, trial on 0.5.0: on one held head 90 of 93 checks
  ended `no_report` from one read, while 3 sat out the `unavailable` cooldown and kept the head
  held): after a head's read loop, `_settle_from_run` gives every check of that read whose JUnit
  state is still open `no_report` when the reader already knows its run's whole answer
  (`JUnitReader.known_no_report`: completed run, or ended attempt, with a listing that holds no
  `plotroom-junit-<run>-` artifact). No request is made, the visit order does not matter, and it
  holds on an open PR's read as well as the held pass. Test:
  `tests/test_junit_drain.py::test_checks_in_a_cooldown_take_their_runs_whole_answer`, which
  fails without the settle pass.

## Plan Change Log

- 2026-12-05: a normal release from the held pass stores `JUNIT_RELEASED`, not an empty mark. An
  empty mark cannot be told from a failed first read, and released PRs (up to 8 a poll, drained 2
  a poll) sorted by `as_of` would crowd out a `waiting-for-review` merge or a new merge whose first
  read failed. `TERMINAL_DETAIL_TARGETS` sorts `JUNIT_RELEASED` and `JUNIT_WAIT_ENDED` last, which
  keeps "the 2 terminal slots keep serving new merges and closes first"; a failed full read keeps
  either mark. Pinned in `test_a_merge_held_for_junit_takes_no_terminal_slot`.
- 2026-12-05: the give-up after `MAX_JUNIT_WAITS` passes in the held pass stores a new mark,
  `JUNIT_WAIT_ENDED`, not an empty one. With an empty mark, a PR whose head another (open) PR
  still reads keeps open checks, so its terminal full read would hold it again at `:1`: 30 more
  passes and a repeated "left the poll" warning, where the baseline stamped it. With the new mark
  the PR still gets its one full read in a terminal slot, which then stamps it. A normal release
  still stores the empty mark, as planned. Pinned by the `checks_only` parametrization of
  `tests/test_merged_junit_reads.py`.

- 2026-12-05 (coordinator review): (1) the stall no longer refuses before the report is looked
  for. A stalled run's artifacts are listed once; with no report in them the stall decides for all
  its checks in that one lookup, and otherwise each check takes the per-check path and is refused
  as stalled only where it would have been `pending`, so an uploaded report is still read. Both
  refusals are raised from one place, so a run's checks share one cause. (2) `junit_cooldowns=False`
  skips only the miss and unavailable cooldowns: an ineligible check keeps its cooldown, so a held
  head with more than 8 foreign-head suites settles. (3) The held pass skips every PR whose attempt
  the main loop recorded this poll, so a merge first held by its full read ends the poll at
  `waiting-for-junit:1`. (4) The held pass reuses only heads the main loop read for an open PR
  (a failed read included); a head read only for a merged or closed PR, or for main, gets its own
  visit on the held budget. Docs: the worst-case annotation re-read, the held group in the polling
  summary, and the stall's scope (the attempt's age, hosted runners included; uploaded reports
  still read). Tests: `test_a_report_uploaded_in_a_stalled_run_is_still_read`,
  `test_a_held_head_of_many_foreign_suites_converges_without_cooldowns`,
  `test_a_new_merge_held_by_its_full_read_spends_one_pass_a_poll`,
  `test_a_held_head_read_only_for_a_merged_pr_gets_its_own_turn`; each failed before its fix.

- 2026-12-05 (PR review, two findings): (1) an open PR's read of a shared head that left a check
  `deferred` or `retry_deferred` gave the held PR no turn, so its mark stands. The head is not read
  again in that poll, since a second check read would unbind the open PR's commit statuses. This
  narrows the matrix row "attempt recorded from that read" to a read that left nothing waiting, as
  the Approach's "every pass it spends had a turn" requires. (2) The held pass starts no further
  head after `MAX_HELD_REQUESTS` (100) requests, counted by the read client. Tests:
  `test_an_open_prs_read_with_no_lookup_turn_spends_no_held_pass`,
  `test_a_held_pass_starts_no_head_once_its_requests_are_spent`; both failed first.

## Review Triage Log

Pass 1 (quick lens): 2 medium, 4 low, 0 false, 0 maybe-false.

| Finding | Verdict | Route | Evidence / action |
|---|---|---|---|
| A PR held by its full read is recorded again by the held pass in the same poll | medium | patch | Real: held targets are read after the main loop writes its marks. The held pass now skips PRs recorded this poll. |
| `junit_cooldowns=False` also skips the ineligible cooldown | medium | patch | Real: a re-read ineligible check can be deferred into an open state. The ineligible cooldown is honored. |
| A held PR on a main or history head spends a pass with no lookup turn | low | patch | Real for PR-less or non-open heads; the held pass now reuses only open-PR reads. |
| Docs understate the annotation reads and omit the held group from the polling summary | low | patch | Real; both corrected. |
| The stall rationale is wrong, and an uploaded report in a stalled run is never read | low | patch | Real: the stall is on the attempt's age. An uploaded report is now read; docs corrected. |
| Plan Change Log wording contradicts the code on the release mark | low | reject | The fix is to edit this build's plan; the first entry records the mark used. |

## Design Notes

**Bound a poll, held pass only:** at most `HELD_JUNIT_PULL_BUDGET` (16) held PRs are selected. They are visited only while the held `JUnitBudget` (8 lookups, 8 s) has a lookup left. Each visit costs one check-list read (a request per 100 checks), plus the charged lookups, each a bounded set of reads as in #415.

**Why `run_started_at` is the boundary:** it marks the start of the run's latest attempt and does not move while that attempt waits. A job cannot complete before its own attempt starts. So a check that completed earlier ran in an earlier attempt, and that attempt has ended. The trial run fits this: all 183 checks completed on 2026-12-01 between 03:51 and 04:06Z, and the latest attempt began 2026-12-02T16:51:09Z.

**Why 6 hours:** GitHub caps a job on a hosted runner at 6 hours of execution. Self-hosted runners allow up to 24 hours queued and 5 days of execution, and a check on such a runner loses its JUnit read past the limit. The 30-pass give-up still applies if it is reached first, with its own cause.

## Verification

**Commands:**
- `uv run pytest -n auto` -- expected: all pass
- `uv run ruff check . && uv run ruff format --check .` -- expected: clean
- `uv run pyright` -- expected: 0 errors
- `uv run python scripts/depcheck.py` (or the repo's depcheck command) -- expected: ok
