---
id: 9
type: story
title: "A worker reads the CI state and failing-job logs of its own PRs"
parent: none
covers: []
after: []
refined: false
hitl: false
risk: medium
tracker_id: "348"
remote: "https://github.com/mgd43b/plotroom/issues/348"
tracker_status: in-progress
---

# A worker reads the CI state and failing-job logs of its own PRs

## Description

A worker that owns a PR has to fix that PR's CI, but a worker token gets `forbidden` from `ci_log` ("only the clerk and orchestrator may read job logs"), `prs` and `merge_gate`. A trial found this while wiring Codex workers to the 0.2.5 daemon. A clerk token is no answer: the clerk role also has write tools, and workers never merge, arm or post for the clerk.

Opening the role check alone is not enough. `ci_log` serves only the logs Plotroom kept from the failing jobs of a red `main` run (`_report_red_main` in `src/plotroom/adapters/github/details.py`); it never fetches a PR's job logs. So this story also has Plotroom keep the failing-job logs of a PR, within the same keep and download limits the red-main logs use (256 KiB, one download, the tail plus a window around the first failure), and only for PRs a worker owns.

A worker owns a PR when the PR is on its lane's branch, or when the PR's branch belongs to no lane and its changed paths match one of the worker's claims. An overlap with another lane's PR never makes the worker its owner. `prs` and `merge_gate` stay clerk and orchestrator only.

## Requirements

Verify:
- A worker token reads, for a PR it owns, the PR's CI state (each required check's name and conclusion at the current head) and, through `ci_log`, the kept log of each failing job.
- The same calls on a PR the worker does not own, or on a red-main job, still return `forbidden`, and `prs` and `merge_gate` still refuse every worker.
- A PR of another lane whose changed paths overlap the worker's claims returns `forbidden` for both the CI state and `ci_log`.
- A failing job of an owned PR has its log kept the same way a red-main job's is, with the same size limit, not-kept markers and failure offset, and without spending GitHub requests on PRs no worker owns.
- Tests cover ownership by claim and by branch, the refusals, and the kept log.
- `docs/tools.md` describes what a worker may read.

## References

- the role checks — src/plotroom/core/ledger.py (`read_pulls`, `read_job_log`, `merge_gate`), src/plotroom/core/pulls.py (`PULL_READERS`)
- the log keeper — src/plotroom/core/log_keeper.py, src/plotroom/adapters/github/details.py
- the role model — AD-8 in the initiative's architecture spine; R22

## Notes

- Decision: 2026-12-03, filed on mgd43b's go-ahead: "Yes, file both". Requested by the trial's lead.
