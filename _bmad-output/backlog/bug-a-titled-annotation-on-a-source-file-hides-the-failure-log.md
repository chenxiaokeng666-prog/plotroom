---
id: 6
type: bug
title: "A titled annotation on a source file hides the failure log"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P3
tracker_id: "332"
remote: "https://github.com/mgd43b/plotroom/issues/332"
tracker_status: done
---

# A titled annotation on a source file hides the failure log

## Description

The GitHub CI adapter stores the title of any failure annotation as the test id (`src/plotroom/adapters/github/ci.py`), and `main_red` treats an annotation with a test id on a source file as a failing test (`has_test_identity` in `src/plotroom/core/merge_flakes.py`). A failure annotation that is not a test, such as a lint or type-check message with a title on a source file, is therefore reported as a test, and the red-main item skips the log excerpt and the failing tests parsed from the log. 0.2.3 (#328) excludes the workflow's own annotations (path `.github`, which covers `Process completed with exit code 1.` and `::error title=` messages), but not titled annotations on source files.

The flake rules read the same test id, so what counts as a test has to be settled for both uses at once: narrowing it only in `main_red` would make the two readings of one piece of evidence disagree.

## Reproduction

1. A required job on `main` fails in a step that emits a titled error annotation on a source file (for example a linter or type checker with a GitHub problem matcher), and no test fails.
2. Plotroom opens a `main_red` item.
3. The item lists the annotation title as a failing test and carries no log excerpt.

Expected: the item shows the excerpt from the failing step's log, and the annotation as a note, not a test.

## Cause Hypothesis

Annotations carry no field that says they come from a test runner; the adapter takes any title as an identity. A test identity probably needs evidence of its own (a test-runner annotation shape, or a match with a failing test parsed from the log), shared by `main_red` and the flake rules. Found in Kody's review of #328, which the build declined to fix there for this reason.

## Acceptance Criteria

1. **A non-test annotation does not hide the log**
   **Given** a red `main` whose only failure annotation is a titled message on a source file from a lint or type-check step
   **When** Plotroom opens the `main_red` item
   **Then** the item carries the failing step's log excerpt and lists the annotation as a note, not as a failing test
2. **One definition of a test for both uses**
   **Given** the same annotations
   **When** the flake rules and `main_red` read them
   **Then** both agree on which are tests, and a real failing test annotation still opens a flake candidate when it fails and then passes
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- found in review — https://github.com/mgd43b/plotroom/pull/328
- related — https://github.com/mgd43b/plotroom/issues/305

## Notes

- Decision: 2026-12-02, filed on mgd43b's go-ahead: "Yes, file it".
- Done: 2026-12-03, verified live on 0.2.4 against a real red main on the trial repository: follower jobs' titled annotations were listed as notes with each job's own error line as the excerpt, none as failing tests, and a real pytest failure kept its test id and assertion excerpt. Built in https://github.com/mgd43b/plotroom/pull/333; issue #332 closed.
