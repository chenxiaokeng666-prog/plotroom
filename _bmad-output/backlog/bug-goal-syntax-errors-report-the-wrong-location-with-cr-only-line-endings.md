---
id: 79
type: bug
title: "A goal syntax error reports the wrong line and column with CR-only line endings"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "474"
remote: "https://github.com/mgd43b/plotroom/issues/474"
tracker_status: backlog
---

# A goal syntax error reports the wrong line and column with CR-only line endings

## Description

The goal parser treats a carriage return as whitespace, but its error position counts only line feeds. With CR-only line endings, an error points the operator to the wrong line and column.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Parse `every issue where state=open`, a line break, then `satisfies state=pending`.

Actual: with CR as the separator the error is at line 1, column 46; with LF or CRLF it is at line 2, column 17, at the same `pending` token.

Expected: line 2, column 17 for all three.

Reproduced on main `9a98895` in a parametrized unit test (the LF and CRLF cases pass).

## Cause Hypothesis

The position formatter counts `\n` only, while the scanner skips any whitespace, `\r` included.

## Acceptance Criteria

1. **Every line ending gives the same position**
   **Given** the same goal with LF, CRLF or CR line endings
   **When** it fails to parse
   **Then** the error names line 2, column 17, as it does with LF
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Goal syntax errors report the wrong location with CR-only line endings"
- Goals — docs/features.md, "Operator goals"

## Notes

- Code locations, for the builder: the position formatter in `src/plotroom/core/goal_language.py`.
- Risk: low, because error position text only.
