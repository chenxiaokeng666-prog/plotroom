---
title: 'merge_gate flaps between pending and stale on an open PR'
type: bugfix
ticket: 27
created: '2026-12-01'
status: built
baseline_revision: 'fcfb4fbef0a127801c2382fa7fbe2ef783ee4283'
route: oneshot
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

**Problem:** On a busy repository `merge_gate` for an open PR with CI running alternates between `checks_pending` and `pr_stale` or `checks_stale` and never settles. The reproduction (8 open PRs, a merged-PR backfill running, 0.5 s per GitHub request, default 60 s poll, 2 min window) shows the cause is cadence, not rotation. `GitHubPoller.run` sleeps `poll_seconds` after the list poll and the whole detail pass, so one cycle takes the pass time plus 60 s, while the gate's window is 120 s. Whenever the pass takes longer than 60 s, every input outlives the window just before its next refresh. With 17 or fewer open PRs every PR is visited each pass, and the backfill runs after the gate's inputs are refreshed, so neither rotation nor backfill starvation is the cause; the backfill only lengthens the pass.

**Approach:** Hold the cadence: the poller waits only what is left of `poll_seconds` after the cycle, never less than a quarter of it. The gate, its window and its inputs do not change, so evidence that is really older than the window still refuses. Log a warning when a cycle takes longer than the window, so an overloaded poller is visible instead of looking like a flapping gate.

**Polling keeps up** means list poll plus detail pass finish within `max_age` minus the rest floor (1.75 x `poll_seconds`, 105 s at the default). Beyond that the gate refuses honestly.

</frozen-after-approval>

## Implementation Notes

- Route oneshot: the source change is one loop in `adapters/github/__init__.py`; the larger part is the reproduction test.
- Candidates weighed and not chosen: refreshing running-CI PRs first (every open PR is already visited each pass at or under 17); a separate backfill budget (the backfill already runs last and is capped at an eighth of the window); deriving `max_age` from the measured cadence (it would loosen the guard the gate exists to keep); an on-demand refresh inside `merge_gate` (it lives in `core/ledger.py`, costs a dozen or more requests per call, and `confirm_merge_gate` already does it for pinned MERGE rechecks).
- Consequence to watch: a repository whose pass takes 30-100 s is now polled every 60-105 s instead of every pass-plus-60 s, so its request rate rises by up to 1.7x. Rate limits still stop the pass and set a cooldown.

## Plan Change Log

## Review Triage Log

- Medium, patched. A wall clock stepped back during a cycle made the wait longer than the interval; the cycle time is now clamped at zero and a test covers it.
- Medium, patched. The warning fired only above two intervals, but the gate flaps from 1.75; the threshold is now the window less the rest floor, and the docs say so.
- Medium, documented. The 1.75-interval bound assumes steady cycles; the hourly full walk and a rate-limit cooldown can still age evidence. The docs now say so.
- Medium, patched (PR review). A cooldown the detail pass starts was not seen by the loop, so it could wake early into it; the loop now re-reads the cooldown after the pass and waits it out as before.
- Declined (PR review). Measuring the cycle with a monotonic clock: evidence is stamped with the wall clock, so a step back already makes it future-dated and refused until it catches up; the clamp only keeps the wait at one interval.
- Low, rejected. The warning latch re-arms on a short cycle, so it can repeat; harmless and rare.
- Low, patched. A test assertion that held on the old loop was joined by one that checks the pass time counts against the interval.

## Verification

**Commands:**
- `.venv/bin/python -m pytest tests/test_merge_gate_cadence.py -q` -- expected: pass; fails on the baseline loop
- `.venv/bin/python -m pytest tests/test_merge_gate*.py tests/test_merge_flakes.py tests/test_github*.py tests/test_merge_controller_e2e.py tests/test_merge_sha_backfill.py tests/test_transport_contract.py` -- expected: pass

## Reopened: the live trial of 0.2.1 (2026-12-02)

The frozen Intent above held the gate's window fixed and rejected deriving it from the cadence. A trial of 0.2.1 on a busy private repository (about 790 merged PRs, 35 to 50 checks per PR) showed that was wrong for large repositories: at `poll_seconds = 60` a cycle took 278 s against a 120 s window, so `merge_gate` still cycled through `pr_stale`, a real answer and `checks_stale` every 2.5 to 3 minutes. At `poll_seconds = 180` (a 360 s window) it held for nine minutes. The warning logged once and never again, and `main_no_verdict: could not list the CI runs` appeared intermittently. The owner reopened the issue. This section supersedes the frozen Intent's "the gate, its window and its inputs do not change"; the frozen text is left as written.

**Cause.** Every gate input is refreshed once per cycle, so its age just before the refresh is the cycle's period. Holding the cadence (0.2.1) fixes only a cycle that fits the window. A cycle longer than the window outlives it however healthy polling is. `main_no_verdict` (detail "could not list the CI runs") is returned whenever `main_ci` is missing, incomplete or older than the window. Reading the code, a slow cycle produces it in the gap between `main_ci` going stale and the PR's checks going stale, but the fixture could not reproduce it: the earlier rules (`pr_stale`, `checks_stale`, `review_threads_incomplete`) refuse first. A rate limit that leaves `main_ci` incomplete returns the same message. So: probably the same overrun, not reproduced, and not separable from a rate-limited `main_ci` read from here. A live log line "GitHub projection refresh failed" for `main_ci`, or a rate-limit cooldown, would show the other cause.

**Reproduction.** `tests/test_merge_gate_cadence.py::test_a_cycle_slower_than_the_window_does_not_flip_the_verdict`: 2 s a request gives a cycle of about 280 to 340 s at the default 60 s poll. On the baseline the gate answers `pr_stale` after the first cycle; with the fix every judgment after it is `checks_pending`.

**Fix (option 1 of three).** The poller measures each committed cycle's period (the cycle plus its rest) and records the longest of the last five in the `poll_cycle` resource. `merge_gate` widens its window to twice that period, never below the configured window and never above 15 minutes, and sets the pull request row window to the longer of 62 periods and the time the poller has seen between full list walks (rows no recent change touched are refreshed only by the walk; reviewing the first version showed a window of 62 recent periods strands them when cycles speed up again, and a cap of 62 x 450 s was too short for 600 s cycles, which fit the window). Chosen because it adds no setting, changes nothing for a repository whose cycle fits, and a stopped poller or a cycle past the cap still refuses. Not chosen: trimming the pass (35 to 50 checks per PR has no bound to trim to) and an on-demand re-read inside `merge_gate` (a dozen or more requests per call; `confirm_merge_gate` already does it for pinned MERGE rechecks). The window helper lives in `core/merge_gate.py` and rides on `GateSnapshot.poll_cycle`; `ledger.merge_gate_policy.max_age` stays as configured, so the poller's own backfill, job-log and review budgets do not grow with the cycle.

**Reporting.** An overrunning cycle is reported at most once every 10 minutes with the count and the longest, and says whether the window stretched or even the cap is too short.

**Consequences and limits.** The window is longer on a slow repository, so a PR's evidence can be up to ten minutes old at a 280 s cycle; the docs say so (`docs/features.md`, "Large repositories"). The first slow cycle after a start, the hourly full walk and a rate-limit cooldown can still age evidence past the window once; a cooldown is not counted as a period. `core/main_red.py` builds its own snapshot; it now loads the measure too, because the red-main report runs after the pass and would otherwise read `main_ci` as unreadable on a slow cycle (found in PR review).

**Verification.** `tests/test_merge_gate_cadence.py` (steady verdict at a 280 s cycle, a cycle past the cap refuses, a stopped poller refuses past the stretched window and the longer pull request window, one fast cycle does not shrink the window, a cooldown is not counted, one report per interval), `tests/test_merge_gate_window.py` (the window rules, bad records, the `main_ci` case).

**Review (quick, one independent reviewer on the diff, plus PR review).**
- High, patched. A pull request row window of 62 recent periods strands untouched rows when cycles speed up again; it now also follows the span between full walks. A cap of 62 x 450 s was too short for 600 s cycles; the cap is 62 x 15 minutes.
- Medium, patched (PR review). Red-main reporting built a snapshot without the measure.
- Medium, patched. A huge integer in the record raised `OverflowError` in the gate; the reader now ignores it, with a test.
- Medium, accepted and documented. A forward clock step or a paused process inflates one period, and GitHub timeouts count as cycle time, so the window can sit at its cap for five cycles when nothing is slow. The loosening is bounded by the caps and evidence still refuses once older than the window.
- Medium, accepted and documented. The record's own `as_of` is not consulted, so after the poller stops the window stays stretched; evidence still refuses once its own age passes the window, so the exposure is the stretched window, not unbounded.
- Medium, left as a known limit (documented in `docs/features.md`). A cycle that includes the hourly full walk is longer than the last five periods remember, so one answer per 60 cycles can still go stale on a large repository. Keeping the longest walk cycle would hold the window wide for about three hours after any slow walk; not worth it.
- Low, accepted. Tests that would pass without the fix (the cap and the polling-stops cases) are negative guards beside the reproduction that fails on the baseline.
- Medium, patched (Kody). A new measured period changes what the merge controller may conclude from evidence it already holds, so the poller now marks every open pull request for reconciliation in the same transaction that saves the record, when the period changes (the walk span changes every cycle and does not).
- Low, patched (Kody). The docs presented the 15-minute cap as an absolute maximum; it limits only the automatic widening.

## Reopened again: the live trial of 0.2.2 (2026-12-02), ticket 29 (#326)

The first cycle after a start had no measured period, so the configured window applied and the gate flapped for about three minutes (first cycle 189 s) before the measure landed. Fixed in the same PR as the red-main log fixes; the ticket is `bug-merge-gate-flaps-until-the-first-polling-cycle-is-measured` (filed in the ticket tree by #327).

**Fix.** The poller records `began` in the `poll_cycle` resource when a cycle starts and removes it when the cycle ends (a cooldown or a failed poll also ends it without a measure); the measured `period` and `walk_span` stay as they were. `widen_for_cycle(snapshot, policy, now)` uses the time since `began` as the period when none is measured: the cycle in progress has lasted at least that long. The window stops growing at the 15-minute cap, so a poller that stopped mid-cycle still turns stale (within the cap; a stopped poller cannot be told apart from a slow first cycle sooner). A measured period always wins, so a restart that finds an earlier process's measure behaves as before.

**Verification.** `tests/test_merge_gate_cadence.py::test_the_gate_is_steady_through_the_first_cycle_before_any_period_is_measured` (fails on the 0.2.2 code: `checks_stale`/`pr_stale` during the first cycle) and the cooldown test's check that no cycle is left marked in progress; `tests/test_merge_gate_window.py` (the lower bound, the cap, a measure wins, bad marks, `main_ci` through a slow first cycle and a stopped poller).

**Review Triage (ticket 29, quick lens).**
- medium, patched: the mark was written every cycle, an extra writer transaction each; it is written only while this process has measured no cycle.
- medium, patched: the lower bound also widened the pull request row window 62-fold; it now widens only the evidence window (the first poll of a process is a full walk); asserted in `test_a_cycle_in_progress_stretches_the_window_until_one_is_measured`.
- medium, accepted and documented: a mark left by a killed poller holds the window at the cap until the next cycle writes its own; evidence still goes stale at the cap.
- low, accepted: a measured period beats the mark, so one unusually long cycle after a measure (the full walk) is not covered; `max(period, elapsed)` would cover it and is a follow-up if a trial shows it.
- Medium, patched (Kody). A window of twice the elapsed time grew faster than evidence aged, so evidence stale at the start of the cycle could turn fresh again. The cold-start window is now the configured window plus the elapsed time, capped, so the cutoff stays where it was at the start; `test_evidence_does_not_turn_fresh_again_while_the_first_cycle_runs`. This supersedes the "twice the lower bound" wording above.
- Medium, patched (Copilot). With a short `poll_seconds` the pull request row window was shorter than the widened evidence window; it is floored at that window (no multiplier).
