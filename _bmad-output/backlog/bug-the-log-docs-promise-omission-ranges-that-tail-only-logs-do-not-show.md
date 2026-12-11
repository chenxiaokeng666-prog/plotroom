---
id: 80
type: bug
title: "The CI log docs promise an omission line that a log kept from its tail does not have"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "475"
remote: "https://github.com/mgd43b/plotroom/issues/475"
tracker_status: backlog
---

# The CI log docs promise an omission line that a log kept from its tail does not have

## Description

The tool guide says a kept log marks every range it leaves out with a `##[plotroom]` line. When the failing step fits in the tail, the keeper keeps the tail alone, deliberately and with tests that pin it, and adds no such line. An operator sees `truncated` and the byte count but no line number for where the kept text starts.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Send a build log over 256 KiB with the failure near the end through the keeper.
2. Page the kept text.

Actual: the text starts at an original line past 1 and has no `##[plotroom]` line.

Expected: the docs describe what the tail-only case shows.

Confirmed on main `9a98895` by a scratch run (352,263 bytes kept to 261,799, first kept line 258, no marker) and by the pinned assertions in the runner failure-log tests.

## Cause Hypothesis

The docs were written for the head-and-failure case and not narrowed for the tail-only case, which the #305/#306 plan kept on purpose.

## Acceptance Criteria

1. **The docs match the keeper**
   **Given** the tool guide's description of kept logs
   **When** an operator reads it
   **Then** it says a log kept from its tail only has no omission line, and that `truncated` and `bytes` show its head is gone
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** the existing tests that pin the tail-only result still pass
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 2

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The log documentation promises omission ranges that tail-only logs do not show"
- Tool guide — docs/tools.md, "How much of a job log is kept"
- Plan — _bmad-output/plan-gh-305-306-runner-failures.md

## Notes

- Assumption: the docs change, not the keeper. Adding a marker would break the pinned tail-only tests and the contract that the kept text starts with the tail's first line.
- Risk: low, because documentation only.
