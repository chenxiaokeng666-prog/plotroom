# Deferred work

- source_plan: `_bmad-output/backlog/bug-a-check-on-an-actions-run-re-run-more-than-five-times-never-gets-its-junit-evidence-plan.md`
  summary: A passed recovery check in an unread JUnit state reads its annotations again on every poll when it has annotations but no pass notices.
  evidence: `_unverified_junit` drops an empty pass set, so the cached-annotations reuse in `fetch_checks` never matches. It costs one annotations request per poll, and the `unavailable` and `deferred` states have the same pattern today.
  ticketed: [Passed recovery checks with unread JUnit re-read annotations](../backlog/bug-passed-recovery-checks-with-unread-junit-re-read-annotations.md)
  built: [Recovery annotation cache plan](../backlog/bug-passed-recovery-checks-with-unread-junit-re-read-annotations-plan.md)
