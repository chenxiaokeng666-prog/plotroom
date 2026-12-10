---
id: 50
type: bug
title: "Passed recovery checks with unread JUnit re-read annotations"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "438"
remote: "https://github.com/mgd43b/plotroom/issues/438"
tracker_status: backlog
---

# Passed recovery checks with unread JUnit re-read annotations

## Description

Plotroom requests the same check annotations from GitHub on every poll when a passed recovery check has unread JUnit and its annotations contain no test-pass notices. This occurs in `unreadable`, `unavailable`, `deferred`, and `retry_deferred`. An unchanged check should reuse the result of the first successful annotation read.

## Reproduction

1. Use a GitHub fixture with a completed successful Actions check identified as a recovery check. Give it one warning annotation, an annotation count of 1, and a JUnit lookup that ends in `unreadable`.
2. Poll the check three times, passing each complete check result to the next poll. Keep the recovery ID, check identity, completion time, and annotation count unchanged.
3. On main at `eab7411d81a4d964ec6a9222514acdb8c693a9da`, the fixture records three annotation requests and one JUnit lookup. The final JUnit cause stays the same and `passed_tests` is absent.
4. Repeat the polls with a temporarily unavailable lookup during its retry cooldown, a first lookup deferred by the poll budget, or a retry deferred by that budget.
   Each unchanged poll requests annotations again. JUnit is attempted when the cooldown has elapsed and the poll budget allows it.

## Cause Hypothesis

`_unverified_junit` drops an empty `passed_tests` value because unread JUnit leaves the pass evidence unknown. `fetch_checks` requires that value to reuse the cached annotation result.

## Acceptance Criteria

1. **An unchanged recovery check reuses the annotation read**
   **Given** a passed recovery check whose JUnit state is `unreadable`, `unavailable`, `deferred`, or `retry_deferred`, with a successful annotation read containing no pass notices
   **When** the same check is polled again with the same complete metadata and annotation count
   **Then** it reuses the annotation result, and pass evidence stays unknown until confirmed. A final JUnit lookup keeps its cause and stays final. Temporary JUnit lookups still follow their existing cooldown and budget rules.
2. **An incomplete annotation read can be retried**
   **Given** a passed recovery check with unreadable JUnit and an incomplete annotation response
   **When** the unchanged check is polled again
   **Then** Plotroom retries the annotation request.
3. **A new pass notice is read**
   **Given** a passed recovery check with unreadable JUnit whose cached annotations contain no pass notices
   **When** the annotation count increases and the new response contains a pass notice
   **Then** Plotroom makes a new annotation request, records the pass notice, and preserves the final JUnit cause.
4. **The poll behavior has regression coverage**
   **Given** GitHub fixtures for a complete read without pass notices in each named JUnit state, an incomplete annotation read, and a later pass notice
   **When** the tests poll each check more than once
   **Then** they assert the request counts, final JUnit cause, and pass evidence specified above. The unchanged-check case fails against the reported behavior.

## References

- Deferred finding — [source plan](bug-a-check-on-an-actions-run-re-run-more-than-five-times-never-gets-its-junit-evidence-plan.md#review-triage-log), pass 1 finding 1

## Notes

- Risk is low because the observed defect adds an annotation request per poll and the final JUnit cause is preserved.
