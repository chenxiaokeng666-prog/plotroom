---
id: 53
type: bug
title: "A failed check-run read logs only its error class, so a ValueError cannot be traced"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "446"
remote: "https://github.com/mgd43b/plotroom/issues/446"
tracker_status: backlog
---

# A failed check-run read logs only its error class, so a ValueError cannot be traced

## Description

When the poller's read of a head's check runs fails, the log line names only the error class and, for an HTTP error, its status and path. A `ValueError` has neither, so the line says "error ValueError" and nothing else. About a dozen places in that read raise `ValueError`, and an operator cannot tell which one fired. One of them, duplicate check IDs, is a race with GitHub's paging. It fails the whole read when a check run is created between two page reads.

## Reproduction

Seen in a trial of the published 0.7.0 on a private consumer repository, 2026-12-06 to 2026-12-10. Of 19 failed check-run reads in the log:

- 7 were `ValueError`, logged by class name only;
- 6 were `ConnectError`;
- 6 were GitHub 5xx.

There were no 401, 403 or 429 responses.

To reproduce the page race with a mock GitHub:

1. Serve a head with 120 check runs, newest first, as GitHub orders them.
2. Create one more check run after page 1 is served and before page 2 is read.
3. Let the poller read the head's checks.

Actual: the read fails with `ValueError` ("GitHub returned duplicate check IDs"). The run that was last on page 1 is first on page 2, and the result count still matches. The log line says only `error ValueError`.

Expected: the log line says where the read failed. A page shift is reported as a page shift.

A scratch probe of the read on main gave this result. `GET /commits/{sha}/check-runs?filter=all` on this repository returns runs in descending ID order.

## Cause Hypothesis

The poller's failure cause keeps the exception's class and, for HTTP errors, status and path, and deliberately never the exception's text. Provider data can appear in that text: a built-in `ValueError` from a timestamp parse quotes its input. That rule is right, but nothing replaces the text. The JUnit lookups' cause, on the same path, also names the file and line where the error was raised, which quotes nothing.

The `ValueError` sites in the check-run read are:

- a check run for another head;
- a malformed field (ID, name, status, conclusion, URL, app, suite, PR number);
- a completion time with no offset, or one that cannot be parsed;
- a page body that is not the expected object or list;
- duplicate check IDs across pages.

Which of these the trial's 7 were cannot be told from the log. The page race needs a head with more than 100 check runs (`filter=all` counts re-runs), and nothing shows that the trial had one. It is the one site with a reproduced trigger, not the proven cause. Invalid JSON is reported as GitHub unavailable, not `ValueError`.

Checked on main at cc20f84, whose `src/` was identical to v0.7.0. A later change on main (#441) touches only how the check-run read reuses annotations, which this ticket does not depend on.

## Acceptance Criteria

1. **A failed read says where it failed**
   **Given** a check-run read that fails with an error that is not an HTTP error
   **When** the poller logs the failure
   **Then** the log line, and the failure stored on the row, name the file and line where the error was raised. For an error raised with a fixed message of Plotroom's own, the message is named too. The text of a built-in or provider error is never logged.
2. **A page shift is reported as one**
   **Given** a head with more than 100 check runs, and a new check run created between two page reads
   **When** the poller reads the head's checks
   **Then** the failure says that GitHub's pages shifted during the read, not "error ValueError". The next poll reads the head again as usual.
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the page shift above. Another covers a malformed check run, and asserts that the log names a location but not the bad value.
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the log already names where the read failed, with the evidence recorded in Notes. This supersedes 1 to 3.

## Boundaries

- A check-run read that fails still leaves the head's checks incomplete. Nothing reads a partial list as complete.
- The log never quotes a provider reply, a query string or a signed URL.

## References

- Release — [Plotroom 0.7.0](https://github.com/mgd43b/plotroom/releases/tag/v0.7.0)
- Failing reads — docs/running.md, "When a GitHub read keeps failing" (what the log names today)

## Notes

- Open question: should a page shift be retried within the same poll, or left to the next poll as a failed read? Either meets criterion 2.
- Code locations, for the builder: `_cause` and `_described` in `src/plotroom/adapters/github/details.py`; `fetch_checks` and `_status` in `src/plotroom/adapters/github/ci.py`, with `_lookup_failure` in the same file as the pattern that names a location; the paging in `src/plotroom/adapters/github/read.py`, which already has a boundary check (`verify_boundaries`) that the check-run read does not use.
