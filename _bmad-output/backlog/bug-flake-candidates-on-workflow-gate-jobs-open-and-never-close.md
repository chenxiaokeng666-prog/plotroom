---
id: 20
type: bug
title: "Flake candidates on aggregate Merge gate / CI checks jobs never close"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "363"
remote: "https://github.com/mgd43b/plotroom/issues/363"
tracker_status: backlog
---

# Flake candidates on aggregate Merge gate / CI checks jobs never close

## Description

In a trial on 0.4.0, a gate job's refusal still opens a flake candidate. A `::error::` annotation with a title lands on the bare path `.github`, and across heads it is read as a failure in a file the pull request did not change, with test identity `not_a_test`. Most open flake candidates in the trial are on `.github`. Candidates opened by an earlier version also stay open for good.

## Reproduction

1. A pull request's gate job fails with one titled annotation on the path `.github`; the pull request changes only a source file.
2. Let Plotroom read the pull request's checks and files.
3. A `flake_candidate` opens with pattern `pr_unchanged_test` and test identity `not_a_test`.
4. Upgrade a store that holds such candidates. They stay open, also after the pull request merges.

## Cause Hypothesis

The cross-head filter in `src/plotroom/core/merge_flakes.py` (`_candidates`) drops paths under `.github/` but not the bare path `.github`, which `classify_annotation` already treats as not a test. Nothing re-reads an open candidate against the current rules.

## Acceptance Criteria

1. **A workflow-channel annotation names no test**
   **Given** a failed check whose annotation is on the bare path `.github`, titled or not
   **When** flake candidates are derived across heads or on the same head
   **Then** no test candidate is opened for that annotation
2. **A stated refusal reason is not a flake**
   **Given** a job with a titled annotation on the bare path `.github`, no annotation that names a test, and a later pass on the same head
   **When** its checks are read
   **Then** no candidate opens, per test or per check
3. **Candidates the current rules would not open close**
   **Given** open candidates on the bare path `.github`, across heads under `.github/`, or of a check now listed in `ignore_checks` for a pull request or same-head pattern
   **When** the upgraded daemon's next tick runs
   **Then** they are closed, and every other candidate stays open
4. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers each of 1 to 3

## References

- src/plotroom/core/merge_flakes.py (`_candidates`, `classify_annotation`)
- found in a trial on 0.4.0, 2026-12-04; first filed from a trial on 0.3.1

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
- Assumption: only a titled annotation on the bare path is a stated reason. A title-less one reads as the runner's own message; a gate job that refuses without a title is named in `ignore_checks`. Candidates found in the trial all had titles, since an untitled annotation could open none.
