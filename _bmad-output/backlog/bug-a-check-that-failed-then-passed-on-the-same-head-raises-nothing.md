---
id: 22
type: bug
title: "A check that failed and then passed on the same head raises nothing"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "381"
remote: "https://github.com/mgd43b/plotroom/issues/381"
tracker_status: backlog
---

# A check that failed and then passed on the same head raises nothing

## Description

In a trial on 0.4.0 a check failed and then passed on the same commit, and Plotroom raised no flake candidate. Three conditions each suppress it: the failure carries only the runner's generic annotation (path `.github`, no title, `Process completed with exit code 1.`); the JUnit read of the failure is deferred or unavailable, which also discards the annotations already read; or the pull request merges while a JUnit read is still deferred, after which its checks are not read again. A lookup that ends `unavailable` records no reason, also when the run published no `plotroom-junit` artifact.

## Reproduction

1. A check fails with only the generic annotation, or its JUnit lookup fails.
2. The same check passes on the same head.
3. No `flake_candidate` opens. Merge the pull request while a JUnit read is deferred: its checks are never re-read.

## Cause Hypothesis

`_candidates` in `src/plotroom/core/merge_flakes.py` opens a check-level candidate only when the annotation list is exactly empty and the pass's JUnit is resolved. `_unverified_junit` in `src/plotroom/adapters/github/ci.py` removes a failure's annotations. The detail pass marks a merged pull request done after one complete read, whatever its JUnit state.

## Acceptance Criteria

1. **A generic annotation suppresses nothing**
   **Given** a failure with no annotation that names a test, only the runner's generic exit message, and a later pass of the same check on the same head
   **When** the checks are read
   **Then** one check-level candidate opens
2. **Unresolved JUnit suppresses nothing**
   **Given** the transition of 1, with no annotation that names a test, and the failure's or the pass's JUnit read deferred or unavailable
   **When** the checks are read
   **Then** one check-level candidate opens
3. **Opening a candidate proves nothing more about main**
   **Given** any of the new cases in 1 and 2
   **When** main flakes are derived
   **Then** no new main-flake proof is recorded from it
4. **A failed lookup keeps the evidence**
   **Given** annotations read from GitHub and a JUnit lookup that fails or is deferred
   **When** the checks resource is saved
   **Then** the failure keeps its annotations
5. **A failed lookup says why**
   **Given** a JUnit lookup that fails
   **When** it fails
   **Then** the daemon logs the check, the error class and a safe cause once per standing cause, never a download location
6. **Deferred reads finish after the merge**
   **Given** a merged pull request whose checks hold a deferred or unavailable JUnit read
   **When** later detail passes run
   **Then** its checks are read again until the read resolves or a bounded number of attempts is used
7. **Tests cover each condition**
   **Given** the test suite
   **When** it runs
   **Then** tests that fail before the fix cover 1, 2, 4 and 6

## References

- src/plotroom/core/merge_flakes.py (`_candidates`)
- src/plotroom/adapters/github/ci.py (`fetch_checks`), src/plotroom/adapters/github/details.py
- found in a trial on 0.4.0, 2026-12-04

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
- Decision: a check-level candidate already represents a failure, so test-level candidates are not added to it when the JUnit read resolves later.
- Assumption: a failure whose annotations name tests still waits for evidence that those tests passed, as before.
