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

**Cause.** Every gate input is refreshed once per cycle, so its age just before the refresh is the cycle's period. Holding the cadence (0.2.1) fixes only a cycle that fits the window. A cycle longer than the window outlives it however healthy polling is. `main_no_verdict` is the same overrun: `determine_main_verdict` returns "could not list the CI runs" whenever `main_ci` is merely stale, and `main_ci` is refreshed just after the list poll, so it and the list cursor go stale together. A rate limit that leaves `main_ci` incomplete reaches the same message; the fixture cannot tell the two apart, and the live trial's cadence (every 2.5 to 3 minutes, with the others) fits the overrun.

**Reproduction.** `tests/test_merge_gate_cadence.py::test_a_cycle_slower_than_the_window_does_not_flip_the_verdict`: 2 s a request gives a cycle of about 280 to 340 s at the default 60 s poll. On the baseline the gate answers `pr_stale` after the first cycle; with the fix every judgment after it is `checks_pending`.

**Fix (option 1 of three).** The poller measures each committed cycle's period (the cycle plus its rest) and records the longest of the last five in the `poll_cycle` resource. `merge_gate` widens its window to twice that period, never below the configured window and never above 15 minutes, and scales the pull request row window (62 periods, which the full list walk refreshes) the same way. Chosen because it adds no setting, changes nothing for a repository whose cycle fits, and a stopped poller or a cycle past the cap still refuses. Not chosen: trimming the pass (35 to 50 checks per PR has no bound to trim to) and an on-demand re-read inside `merge_gate` (a dozen or more requests per call; `confirm_merge_gate` already does it for pinned MERGE rechecks). The window helper lives in `core/merge_gate.py` and rides on `GateSnapshot.poll_cycle`; `ledger.merge_gate_policy.max_age` stays as configured, so the poller's own backfill, job-log and review budgets do not grow with the cycle.

**Reporting.** An overrunning cycle is reported at most once every 10 minutes with the count and the longest, and says whether the window stretched or even the cap is too short.

**Consequences and limits.** The window is longer on a slow repository, so a PR's evidence can be up to ten minutes old at a 280 s cycle; the docs say so (`docs/features.md`, "Large repositories"). The first slow cycle after a start, the hourly full walk and a rate-limit cooldown can still age evidence past the window once; a cooldown is not counted as a period. `core/main_red.py` builds its own snapshot without the measure; it runs inside the pass, on fresh evidence.

**Verification.** `tests/test_merge_gate_cadence.py` (steady verdict at a 280 s cycle, a cycle past the cap refuses, a stopped poller refuses past the stretched window and the longer pull request window, one fast cycle does not shrink the window, a cooldown is not counted, one report per interval), `tests/test_merge_gate_window.py` (the window rules, bad records, the `main_ci` case).
