---
id: 30
type: bug
title: "One flaky job opens three flake candidates"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "396"
remote: "https://github.com/mgd43b/plotroom/issues/396"
tracker_status: backlog
---

# One flaky job opens three flake candidates

## Description

Since 0.4.1, a check that fails and then passes on the same head opens one check-level candidate when no annotation names a test (`src/plotroom/core/merge_flakes.py`, `_candidates`, pattern `same_head_pass`). In a trial on 0.4.1/0.4.2, one failed test shard opened three candidates:

1. the failed shard itself;
2. a copy of that shard in a later attempt of the same run. GitHub gave it a new job id and check id, but its start, completion, first-step start, runner id and step count match the attempt 1 job, so it is the same execution and not a second failure;
3. the aggregate roll-up job, which failed only because a job it needs failed, with the runner's generic exit message and no annotation that names a test.

Each one is a separate open item for the same flake, so the inbox overstates the flakes. Of 10 new candidates, 8 were distinct failed test-job executions; the other 2 came from this one flake.

## Acceptance Criteria

1. **A carried copy is the same execution**
   **Given** a failed job, and a job in a later attempt of the same run with the same name, start, completion and runner
   **When** flake candidates are derived
   **Then** both count as one failure, and at most one candidate opens for it
2. **A roll-up of a known failure opens nothing of its own**
   **Given** a failed check whose failure has no annotation that names a test, in a run attempt where another failed check already opened a candidate, and a later pass of both on the same head
   **When** flake candidates are derived
   **Then** no separate candidate opens for the roll-up; the existing candidate may name it
3. **Distinct failures still count**
   **Given** two failed jobs with different executions (different start, completion or runner) on the same head, each followed by a pass
   **When** flake candidates are derived
   **Then** each opens its own candidate, as today
4. **Tests and docs**
   **Given** the test suite and `docs/features.md`
   **When** a reader looks up how a re-run flake is counted
   **Then** tests that fail before the fix cover 1 to 3, and the docs describe carried jobs and roll-up jobs

## References

- src/plotroom/core/merge_flakes.py
- src/plotroom/adapters/github/ci.py
- docs/features.md
- related: #381, #363
- found in a trial on 0.4.1/0.4.2, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all three".
- Not a #363 case: #363 covers refusals with a titled annotation on `.github`; the roll-up fails generically.
