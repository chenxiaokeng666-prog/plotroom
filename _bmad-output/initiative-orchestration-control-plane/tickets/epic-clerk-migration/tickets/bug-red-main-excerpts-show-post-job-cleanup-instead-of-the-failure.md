---
id: 14
type: bug
title: "Red-main excerpts show post-job cleanup instead of the failure"
parent: epic-clerk-migration
covers: [R5]
after: [11]
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "305"
remote: "https://github.com/mgd43b/plotroom/issues/305"
tracker_status: in-progress
---

# Red-main excerpts show post-job cleanup instead of the failure

## Description

When main goes red, the main_red item gives each failing job a three-line excerpt taken from the end of its log. For most jobs those lines are GitHub Actions' post-job cleanup (submodule cleanup, orphan processes, a runtime deprecation warning), so the orchestrator learns nothing about the failure. The excerpt should show why the job failed.

## Reproduction

1. On a private repository running 0.1.2, main's CI went red with 11 jobs failing.
2. The main_red item listed 5 jobs (`jobs_omitted` for the rest).
3. For 4 of the 5 (three unit-test shards and a validation job) the excerpt lines were post-job cleanup output. Only an image-build job, which had annotations, gave a reason.
4. `tests` was empty for jobs without annotations or JUnit results.

Expected: each excerpt shows the failing step and the first error line.

## Cause Hypothesis

The excerpt is the last three lines of the job log (`excerpt(..., tail=True)` in the red-main code), and Actions appends cleanup steps after the failing step.

## Acceptance Criteria

1. **Each excerpt shows the failure**
   **Given** a failing job whose log ends with Actions cleanup
   **When** main_red reports it
   **Then** the job's entry names its failing step and the excerpt starts at that step's first error line, and a job without annotations or JUnit still names the failing step
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or the report was mistaken, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md
- built in — https://github.com/mgd43b/plotroom/issues/281

## Notes

- Decision: 2026-12-01, the 0.1.2 trial findings, filed for mgd43b's go-ahead.
- Built: https://github.com/mgd43b/plotroom/pull/309
- Live check: 2026-12-03 on 0.2.4, a real red main with four root-cause jobs. pytest and a plain script job got the right excerpt. A Playwright-reporter job's excerpt was the trailing `show-trace` usage text, not its earlier failing-spec lines, and a node:test job's excerpt was passing lines 15 to 40 lines before its first failure line. Still open: the picker does not recognize those two reporters' failure lines.
