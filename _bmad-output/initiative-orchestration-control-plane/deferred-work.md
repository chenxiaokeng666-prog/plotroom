# Deferred work

- source_plan: `_bmad-output/backlog/bug-a-check-on-an-actions-run-re-run-more-than-five-times-never-gets-its-junit-evidence-plan.md`
  summary: Carry a check's final `unreadable` JUnit state across polls on which the check does not reach `_read_junit`, such as a transient annotations failure, a passed check that drops out of recovery, or the `not can_read` branch.
  evidence: In `fetch_checks`, `details` is rebuilt on every poll, and only `_read_junit` copies the cached state forward. Such a poll drops the state, so the next eligible poll reads the check once more and logs it once more. Today's `unavailable` retry counter has the same pattern.
- source_plan: `_bmad-output/backlog/bug-a-check-on-an-actions-run-re-run-more-than-five-times-never-gets-its-junit-evidence-plan.md`
  summary: A passed recovery check in an unread JUnit state reads its annotations again on every poll when it has annotations but no pass notices.
  evidence: `_unverified_junit` drops an empty pass set, so the cached-annotations reuse in `fetch_checks` never matches. It costs one annotations request per poll, and the `unavailable` and `deferred` states have the same pattern today.
