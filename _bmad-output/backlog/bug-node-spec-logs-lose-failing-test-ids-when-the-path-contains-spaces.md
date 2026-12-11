---
id: 77
type: bug
title: "Node spec logs lose failing test ids when the file path contains spaces"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "472"
remote: "https://github.com/mgd43b/plotroom/issues/472"
tracker_status: backlog
---

# Node spec logs lose failing test ids when the file path contains spaces

## Description

Node's spec reporter prints the location after `test at` unquoted. The parser accepts only a run of non-space characters there, so a test in a file or directory with a space in its name loses its id.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Run a failing test with `node --test --test-reporter spec` in a file named `test sample.mjs`.
2. Locate the failure in the log.

Actual: `tests` is empty. With the file renamed `test_sample.mjs`, one id is found.

Expected: the id is found in both cases.

Reproduced on main `9a98895` with the checked-in spec fixture, path changed to `tests/unit math/math test.js`: `assert () == ('tests/unit math/math test.js:11:3 › multiplies two numbers',)`.

## Cause Hypothesis

The `test at` location pattern allows no whitespace.

## Acceptance Criteria

1. **A spaced path keeps its id**
   **Given** a Node spec log whose failing test's path contains spaces
   **When** the failure is located
   **Then** its id is the full path, line, column and name
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 2

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Node spec logs lose failing test IDs when the file path contains spaces"
- Related — https://github.com/mgd43b/plotroom/issues/305
- Annotations as tests — docs/tools.md, "Which annotations are tests"

## Notes

- Code locations, for the builder: the `test at` pattern in `src/plotroom/core/job_failure.py`.
- Backlog 76 is built after this one: it reads the Node ids this ticket fixes.
- Risk: low, because one parsing pattern.
