---
id: 5
type: bug
title: "Daemon and timing tests fail on a loaded machine"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "329"
remote: "https://github.com/mgd43b/plotroom/issues/329"
tracker_status: done
---

# Daemon and timing tests fail on a loaded machine

## Description

On 2026-12-02, one full local run of the suite on a busy machine (other sessions' suites running at the same time) failed 48 tests, and every one passed on rerun. Nearly all of them start a daemon or subprocess, or wait on a timeout or a cadence. A test that fails and then passes is a bug, so these tests carry timing assumptions that a slow machine breaks. CI has not shown them yet; a slower or busier runner would.

Failures by file:

| Test file | Failures |
|---|---|
| `tests/test_merge_gate_cadence.py` | 11 |
| `tests/test_merge_controller_e2e.py` | 9 |
| `tests/test_kodus_review.py` | 6 |
| `tests/test_transport_contract.py` | 5 |
| `tests/test_search_e2e.py` | 4 |
| `tests/test_migrations.py` | 5 |
| `tests/test_intake.py` | 2 |
| `tests/test_proxy_server.py` | 2 |
| `tests/test_watch.py` | 2 |
| `tests/test_openrouter.py` | 1 |
| `tests/test_search_recovery.py` | 1 |

## Reproduction

1. Load the machine, for example by running two or three copies of the suite at once, or by running it under a CPU limit.
2. Run the full suite once.
3. Tests in the files above fail; rerun on an idle machine, they pass.

Expected: the suite passes or fails the same way on a busy machine as on an idle one.

## Cause Hypothesis

Wall-clock deadlines and sleeps sized for an idle machine: daemon start-up and shutdown waits, subprocess timeouts, and cadence tests that measure real elapsed time instead of an injected clock. Unconfirmed; the first error line of each failure was not kept, so the first step is to reproduce under load and record them.

## Acceptance Criteria

1. **The suite holds under load**
   **Given** the machine loaded as in the reproduction
   **When** the full suite runs several times
   **Then** every run gives the same result as on an idle machine, with no test failing on one run and passing on another
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** the fix removes the timing assumption at its source (an injected clock, a readiness signal instead of a sleep, or a deadline scaled for CI), not by raising timeouts alone, and each changed test still fails on the defect it guards
3. **Or: no change is needed, with proof**
   **Given** the machine loaded as in the reproduction
   **When** the full suite runs several times on the current code under load, as in criterion 1
   **Then** every run passes, and the load conditions and the result of each run are recorded in Notes; only then does this criterion supersede 1 and 2

## References

- found while building — https://github.com/mgd43b/plotroom/pull/328

## Notes

- Decision: 2026-12-02, filed on mgd43b's go-ahead: "Yes, file it".
- Done: 2026-12-03, built in https://github.com/mgd43b/plotroom/pull/335. Verified under a controlled load that freezes the test process group: 140 ms of every 160 ms (about 8x) and 300 ms of every 320 ms (about 16x). The affected files (185 tests) passed in three concurrent runs at both, where the old code failed 2 and 5; the whole suite (2,309 tests) passed in two concurrent runs at about 8x on the final commit. Remaining fixed budgets that never failed are listed in the PR. Issue #329 closed.
