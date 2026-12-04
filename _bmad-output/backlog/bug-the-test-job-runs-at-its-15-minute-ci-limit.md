---
id: 18
type: bug
title: "The test job runs at its 15-minute CI limit"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "373"
remote: "https://github.com/mgd43b/plotroom/issues/373"
tracker_status: backlog
---

# The test job runs at its 15-minute CI limit

## Description

CI's `check` job (`.github/workflows/ci.yml`, `timeout-minutes: 15`) runs lint, pyright, the dependency check and then `uv run pytest` on a single process. As the suite has grown (about 2,700 tests), the job now takes almost all of its limit on GitHub's hosted runners:

| Run | check (python 3.14) | check (python 3.15) |
|---|---|---|
| main, 2026-12-03 16:59Z | 14 min 31 s | 10 min 54 s |
| main, 2026-12-04 03:01Z | 14 min 07 s | 13 min 16 s |
| main, 2026-12-04 03:22Z | 13 min 35 s | 13 min 10 s |
| PR #371 head, 2026-12-04 03:41Z | cancelled at 15 min 15 s | 14 min 10 s |

`check (python 3.14)` and `check (python 3.15)` are required checks, so a slow runner cancels a required job with no test failing. That blocks the PR, the release PR, or `main`. On 2026-12-04, #371 was merged by hand after its 3.14 job was cancelled this way.

## Reproduction

1. Open any PR on current `main`.
2. Watch the `check` jobs. They finish in 13 to 14.5 minutes. On a slower runner they are cancelled at the 15-minute limit, and the run concludes `cancelled`.

Expected: the job finishes with clear headroom under its limit, and the limit still catches a hung test.

## Cause Hypothesis

The test step is serial, and the suite's runtime has grown with every feature. Some tests run real daemons, child processes and stdio proxies, with patience guards scaled for loaded machines. Raising the limit alone would only move the cliff, so the fix should cut the job's wall time. Candidates are running tests in parallel (for example `pytest-xdist`, if the daemon and port fixtures allow it), splitting the suite across jobs, or speeding up or marking the slowest tests. Which of these is right is for the build to measure and decide.

## Acceptance Criteria

1. **Headroom**
   **Given** the `check` job on GitHub's hosted runners
   **When** it runs on `main` and on a PR
   **Then** it finishes in at most 10 minutes of wall-clock time, and in at most two-thirds of its limit, on both Python versions, over at least three runs; raising the limit alone does not meet this
2. **Hangs still stop**
   **Given** a test that hangs
   **When** CI runs
   **Then** the job still stops at its limit, and the failure names the test or the step that hung
3. **No new flakes**
   **Given** the change (parallel runs or a split)
   **When** the full suite runs three times in CI and under the repository's load throttle locally
   **Then** no test fails or flakes. Any test that cannot share a process or port is fixed or isolated, never retried
4. **Visible duration**
   **Given** a CI run
   **When** a reader looks at it
   **Then** the slowest tests are listed (for example `--durations`), so the next drift toward the limit shows up early
5. **Docs**
   **Given** the contributor docs
   **When** a reader looks up how CI runs the tests
   **Then** they describe the parallel or split setup and how to run it locally

## References

- .github/workflows/ci.yml (`check` job), pyproject.toml (pytest settings)
- the cancelled run: https://github.com/mgd43b/plotroom/actions/runs/47261102738
- load testing: the process-group freeze throttle used for #329 (`throttle.py RUN_MS STOP_MS -- command`, in the body of https://github.com/mgd43b/plotroom/pull/335); `tests/patience.py` holds the tests' deadline helpers, not the throttle

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "Yes, file it".
