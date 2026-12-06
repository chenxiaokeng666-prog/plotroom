---
id: 11
type: bug
title: "Kept job logs are never deleted"
parent: none
covers: []
after: [9]
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "353"
remote: "https://github.com/mgd43b/plotroom/issues/353"
tracker_status: done
---

# Kept job logs are never deleted

## Description

Plotroom keeps a failing CI job's log, up to 256 KiB, as a `job_logs` GitHub resource keyed by job id. Since #305/#306 it does so for each failing job of a red `main` run, and since #348 (https://github.com/mgd43b/plotroom/pull/351) also for each failing job of an open PR a worker owns. Nothing ever deletes one. On a busy repository, every red PR push adds up to ten more, so the store and its backups grow without bound, mostly with logs nobody can reach any more: the job is no longer on the PR's head, the PR is closed, or the red-main item has cleared.

## Reproduction

1. A worker owns an open PR whose CI fails, and Plotroom keeps the failing jobs' logs.
2. The worker pushes a fix, CI passes, and the PR merges.
3. The kept logs of the old head's jobs stay in the store for good. The same holds for a red `main` run's logs after its item closes.

Expected: a kept log is deleted once no item, PR head or reader can need it, after a grace period long enough for a just-closed item to still be read.

## Cause Hypothesis

`save_github_resource(..., JOB_LOGS, ...)` in `src/plotroom/adapters/github/details.py` has no matching delete, and no retention rule exists for `job_logs`. A sweep in the poller (or the existing store maintenance, if there is one) could delete a kept log when its job belongs to neither the current head of an open PR nor an open red-main item, and it has been unreachable for longer than a grace period.

## Acceptance Criteria

1. **Unreachable logs are deleted**
   **Given** a kept log whose job is on no open PR's current head and in no open red-main item, and the grace period has passed
   **When** the sweep runs
   **Then** the log is deleted
2. **Reachable logs stay**
   **Given** a kept log of a failing job on an open PR's current head, or in an open red-main item, or one that became unreachable within the grace period
   **When** the sweep runs
   **Then** the log stays in storage, and `ci_log` returns it to any caller its access rules allow (a worker that no longer owns the PR still gets `forbidden`)
3. **The sweep is cheap**
   **Given** a store with many kept logs
   **When** the sweep runs
   **Then** it uses no GitHub requests and runs in bounded time per cycle
4. **Tests and docs**
   **Given** the test suite and `docs/tools.md`
   **When** a reader looks up how long a log is kept
   **Then** tests cover 1 to 3, and the docs state the retention rule and the grace period

## References

- where logs are kept: src/plotroom/adapters/github/details.py, src/plotroom/core/log_keeper.py, src/plotroom/core/worker_ci.py
- found by the #348 lane: https://github.com/mgd43b/plotroom/pull/351

## Notes

- Decision: 2026-12-03, filed on mgd43b's go-ahead: "Yes, file it".
- Verification scope, 2026-12-05: The trial verified deletion after the grace period. Tests covered the deletion timing, sweep request cost, and `ci_log` returning `not_found` for a deleted log. [Closing comment](https://github.com/mgd43b/plotroom/issues/353#issuecomment-7432191442)
