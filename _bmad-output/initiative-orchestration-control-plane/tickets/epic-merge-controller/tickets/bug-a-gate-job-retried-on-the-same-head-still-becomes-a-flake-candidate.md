---
id: 28
type: bug
title: "A gate job retried on the same head still becomes a flake candidate"
parent: epic-merge-controller
covers: [R6]
after: [22]
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "316"
remote: "https://github.com/mgd43b/plotroom/issues/316"
tracker_status: done
---

# A gate job retried on the same head still becomes a flake candidate

## Description

`ignore_checks` keeps a named job out of PR unchanged-path flake candidates, but a job that fails and then passes on its own retry on the same head becomes a same-head candidate whatever `ignore_checks` says. A merge-policy job that a workflow re-runs once main turns green behaves exactly like that, so naming it in `ignore_checks` does not stop the false positives the 0.1.1 and 0.1.2 trials saw.

## Reproduction

1. Name a repository's merge-policy job in `ignore_checks`.
2. Main goes red, so the policy job fails on an open PR's head; main goes green and the workflow re-runs the policy job on the same head, which passes.
3. A same-head (fail-then-pass) flake candidate opens for the policy job.

Expected: a job named in `ignore_checks` opens no flake candidate of any kind.

## Cause Hypothesis

Same-head candidate detection (`record_same_head`) does not consult `ignore_checks`; only PR unchanged-path detection does.

## Acceptance Criteria

1. **A named job opens no flake candidate**
   **Given** a job named in `ignore_checks` that fails and then passes on a retry on the same head
   **When** flake candidates are recorded
   **Then** none opens for it, and an unnamed job that does the same still opens one
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or the report was mistaken, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md
- live MERGE check — https://github.com/mgd43b/plotroom/issues/278

## Notes

- Decision: 2026-12-01, from the 0.2.0 trial on a private repository, filed for mgd43b's go-ahead.
- Built: https://github.com/mgd43b/plotroom/pull/319
