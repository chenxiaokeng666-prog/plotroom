---
id: 55
type: bug
title: "One failed tick stops scheduled project work until the daemon restarts, while the project still reads ready"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: high
severity: P1
tracker_id: "450"
remote: "https://github.com/mgd43b/plotroom/issues/450"
tracker_status: backlog
---

# One failed tick stops scheduled project work until the daemon restarts, while the project still reads ready

## Description

A project's scheduled tick refreshes the work-item mirror, records usage-meter readings, reconciles watchers and sweeps settled items. If one tick fails, for example because a write waited past SQLite's busy timeout, the tick loop ends for the life of the daemon. Nothing restarts it, the error surfaces only at shutdown, and `/readyz/<project>` keeps returning 200. The same holds for the action loop and the project's input loops. A transient fault should cost one retry, not all scheduled work until a restart.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895` (report: `_bmad-output/plotroom-bughunt-2026-12-10.md`):

1. Start a disposable daemon with one-second ticks.
2. Hold a second connection's `BEGIN IMMEDIATE` on the project file until a scheduled tick fails with `database is locked`.
3. Release the lock and append to the ledger.

Actual: the append succeeds, but the tick loop has ended. The next tick time stops advancing and `/readyz/demo` still returns 200.

Expected: the failed tick is logged and retried, and scheduled ticks resume once the lock clears.

Reproduced on main `9a98895` in a unit test: a ledger whose first write raises `sqlite3.OperationalError("database is locked")` ends the tick task with that exception.

## Cause Hypothesis

The runtime starts its tick, action and input loops as bare tasks. An exception from one iteration escapes the loop and finishes the task. The runtime only collects task results when it stops.

## Acceptance Criteria

1. **A failed tick is retried**
   **Given** a running project whose tick fails once with `database is locked`
   **When** the lock clears
   **Then** the missed tick runs, later ticks follow the schedule, and the log names the loop and the error class
2. **The other background loops recover the same way**
   **Given** the action loop or an input loop that raises
   **When** the fault clears
   **Then** the loop runs again without a daemon restart
3. **A loop that keeps failing does not flood the log**
   **Given** a fault that persists
   **When** the loop keeps failing
   **Then** retries back off to at most one a minute
4. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
5. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the loop already survives the fault, with the evidence recorded in Notes; this supersedes 1 to 4

## Boundaries

- Shutdown still cancels every loop and finishes within its current deadline.
- The log never quotes exception text, which can carry provider data.

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "One transient SQLite lock stops scheduled project work until restart"
- Readiness — docs/running.md, "GET /healthz shows whether HTTP is running"

## Notes

- Assumption: readiness keeps its meaning (the project can serve its ledger). The fix keeps the loops alive rather than turning readiness red on a transient fault, which would flap the probe.
- Code locations, for the builder: `ProjectRuntime.start`, `_ticks` and `_actions` in `src/plotroom/app/runtime.py`.
- Assumption: criteria 2 and 3 go beyond the report's tick loop. The action and input loops start the same way and fail the same way, and a retry that never backs off would flood the log.
- Open question: whether a loop that keeps failing should surface beyond the log (an item or a metric). Not in this ticket's scope.
- High-risk check beyond the criteria: on the next release, hold a project file's write lock past the busy timeout on a disposable daemon and confirm ticks resume after it is released.
- Risk: high, because a wrong retry can stall or flood every project's scheduled work.
