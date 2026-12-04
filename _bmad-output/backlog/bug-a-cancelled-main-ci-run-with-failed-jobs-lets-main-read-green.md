---
id: 14
type: bug
title: "A cancelled main CI run with failed jobs lets main read green"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: high
severity: P2
tracker_id: "366"
remote: "https://github.com/mgd43b/plotroom/issues/366"
tracker_status: backlog
---

# A cancelled main CI run with failed jobs lets main read green

## Description

In a trial on 0.3.1, during a GitHub Actions incident, the default branch's CI run for the tip commit ended with conclusion `cancelled`, holding 7 jobs concluded `failure` and 2 `cancelled`. Plotroom raised no red-main item and kept no job logs. The main verdict fell back to the previous commit's successful run, so main read green although the tip had no passing run. `determine_main_verdict` in `src/plotroom/core/merge_gate.py` skips every run concluded `cancelled` or `skipped`, and `fetch_main_ci` in `src/plotroom/adapters/github/ci.py` does not read such a run's jobs.

Skipping a cancelled run that a newer run superseded is right (concurrency cancels them routinely). The gap is a cancelled run with failed jobs, and a tip whose only runs were cancelled.

## Reproduction

1. Main's newest completed run for the tip commit is `cancelled` with at least one job concluded `failure`; an older commit's run is `success`.
2. Read the main verdict.
3. It is `green` from the older commit's run.

Expected: main is not reported green when the tip has no passing run.

## Cause Hypothesis

The verdict loop `continue`s on `cancelled` without looking at the run's jobs or whether the run is for the tip. Reading a cancelled tip run's jobs and treating failed ones as red (subject to the flake list, as for a failed run), and treating "only cancelled runs for the tip" as not green, would close it.

## Acceptance Criteria

1. **Failed jobs in a cancelled run count**
   **Given** main's newest completed run for the tip is `cancelled` and has a job concluded `failure` that is not a known flake
   **When** the main verdict is read
   **Then** it is `red`, a red-main item opens, and the failing jobs' logs are kept as for a failed run
2. **A tip with only cancelled runs is not green**
   **Given** every completed run for the tip is `cancelled` with no failed job
   **When** the main verdict is read
   **Then** it is not `green` from an older commit; it says the tip has no completed verdict, and an attention item says so
3. **Superseded cancellations stay ignored**
   **Given** a cancelled run for an older commit, with a newer run for the tip that passed
   **When** the main verdict is read
   **Then** it is `green` from the tip's run, as today
4. **Tests and docs**
   **Given** the test suite and the merge-gate docs
   **When** a reader looks up how main is judged
   **Then** tests cover 1 to 3, and the docs describe how cancelled runs are treated

## References

- src/plotroom/core/merge_gate.py (`determine_main_verdict`), src/plotroom/adapters/github/ci.py (`fetch_main_ci`)
- found in a trial on 0.3.1, 2026-12-04

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "File all four".
