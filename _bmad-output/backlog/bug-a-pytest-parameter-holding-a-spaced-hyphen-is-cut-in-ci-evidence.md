---
id: 78
type: bug
title: "A pytest parameter id holding a spaced hyphen is cut short in CI evidence"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "473"
remote: "https://github.com/mgd43b/plotroom/issues/473"
tracker_status: backlog
---

# A pytest parameter id holding a spaced hyphen is cut short in CI evidence

## Description

pytest's summary line is `FAILED <id> - <message>`. The parser ends the id at the first ` - `, even inside a bracketed parameter id, so a test parametrized as `[input - output]` is reported as `test_case[input` and cannot be told apart from its siblings.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Fail a test whose parameter id is `input - output`.
2. Locate the failure in the job log.

Actual: the id ends at `test_case[input`.

Expected: `tests/test_case.py::test_case[input - output]`, with or without a message after it.

Reproduced on main `9a98895` in unit tests. An existing test (added with #305) pins the cut id for `[a - b]` as a known limit; no doc states it.

## Cause Hypothesis

The summary pattern ends the id lazily at the first ` - `, without regard to brackets.

## Acceptance Criteria

1. **A bracketed id is kept whole**
   **Given** a pytest summary line whose parameter id holds ` - `
   **When** the failure is located
   **Then** the id runs to the closing bracket, and a message after it is still split off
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A pytest parameter containing a spaced hyphen is truncated in CI evidence"
- Related — https://github.com/mgd43b/plotroom/issues/305
- Annotations as tests — docs/tools.md, "Which annotations are tests"

## Notes

- Code locations, for the builder: the summary pattern in `src/plotroom/core/job_failure.py`; the pinned assertion in `tests/test_main_red.py`, which changes with the fix.
- Risk: low, because one parsing pattern.
