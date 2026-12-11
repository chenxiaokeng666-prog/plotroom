---
id: 76
type: bug
title: "A Node test failure annotation loses its structured test identity"
parent: none
covers: []
after: [77]
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "471"
remote: "https://github.com/mgd43b/plotroom/issues/471"
tracker_status: backlog
---

# A Node test failure annotation loses its structured test identity

## Description

A bare GitHub annotation title is read as a failing test when the job's log shows a failing test in the same file with that name. The match only understands pytest-style `path::test` ids, so a Node or Playwright failure, logged as `file:line:col › name`, stays an unstructured annotation.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Take the checked-in Node spec log, which names `math.test.js:11:3 › multiplies two numbers`.
2. Classify a failure annotation with path `math.test.js` and title `multiplies two numbers`.

Actual: an `annotations` row and no `tests` row.

Expected: a `tests` row for that test.

Reproduced on main `9a98895` in a unit test.

## Cause Hypothesis

The log-identity check compares the annotation with logged ids by splitting on `::`, which Node ids do not use.

## Acceptance Criteria

1. **A logged Node test confirms the title**
   **Given** a bare annotation title and a log naming a failing Node test in the same file with that name
   **When** the failure is classified
   **Then** it is a test row
2. **Other titles stay annotations**
   **Given** a bare title the log does not name as a failing test
   **When** the failure is classified
   **Then** it stays an annotation
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A Node test failure annotation loses its structured test identity"
- Matching contract — docs/tools.md, "or the job's log shows a failing test in the same file with that name"
- Related — https://github.com/mgd43b/plotroom/issues/332

## Notes

- Code locations, for the builder: `_in_log` in `src/plotroom/core/main_red.py`; Node ids are built in `src/plotroom/core/job_failure.py`.
- Logged paths can be absolute, while annotation paths are relative to the repository.
- Built after 77, which changes how the same Node ids are parsed (both touch the failure-location module).
- Risk: low, because classification of one annotation shape.
