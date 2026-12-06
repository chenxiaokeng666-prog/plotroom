---
id: 29
type: bug
title: "A check on an Actions run re-run more than five times never gets its JUnit evidence"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "393"
remote: "https://github.com/mgd43b/plotroom/issues/393"
tracker_status: done
---

# A check on an Actions run re-run more than five times never gets its JUnit evidence

## Description

To read a check's JUnit report, `JUnitReader.evidence` (`src/plotroom/adapters/github/junit.py`) finds the check's job by listing the jobs of every attempt of its Actions run, and refuses a run whose `run_attempt` is above `MAX_ATTEMPTS` (5) with "Actions run exceeded the JUnit attempt limit". `src/plotroom/adapters/github/ci.py` treats that error like a temporary failure: it marks the check's JUnit `unavailable`, logs a warning and reads it again on later polls, although the run's attempt count only grows. The check never gets JUnit evidence, so a test that failed and then passed on that run is never seen at test level, and the daemon spends GitHub requests and log lines on a lookup that cannot succeed.

Seen live on 0.4.1 in a private consumer repository on 2026-12-05: 169 such warnings over 115 distinct checks in about 7.5 hours after the 0.4.1 daemon started, and none before it. 0.4.1 added the warning and migration 0029, which re-reads the JUnit of merged checks. 0.4.2 does not change `junit.py`.

## Acceptance Criteria

1. **A check on a run with many attempts gets its evidence**
   **Given** a check whose Actions run has more than five attempts and whose own attempt uploaded a reserved JUnit artifact
   **When** Plotroom reads the check's JUnit
   **Then** it attributes the check to its own attempt and job and reads that artifact, with the same verification as today (repository, head, job, artifact name, size and digest)
2. **The cost does not grow with the attempt count**
   **Given** a run with any number of attempts
   **When** Plotroom reads one check's JUnit
   **Then** it makes a bounded number of GitHub requests that does not depend on how many attempts the run has
3. **A failure a later read cannot change is not retried**
   **Given** a JUnit lookup that fails for a reason a later read of the same check cannot change
   **When** later polls see the check
   **Then** the check keeps a final state with its cause, is not read again, and the warning is logged once for that check
4. **Temporary failures behave as today**
   **Given** a JUnit lookup that fails because GitHub is unavailable, rate-limited or times out
   **When** later polls see the check
   **Then** it is read again within the existing refresh limits

## References

- src/plotroom/adapters/github/junit.py
- src/plotroom/adapters/github/ci.py
- src/plotroom/adapters/store_sqlite/migrations/versions/0029_reread_merged_junit.py
- found in a trial on 0.4.1, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File it".
- The trial is sizing which kinds of jobs the affected checks are and whether their attempts upload JUnit artifacts; that sets how much flake evidence is lost.
- Verification scope, 2026-12-05: All 93 affected checks reached `no_report` in the trial. Those runs uploaded no reports. Tests in #394 and #403 cover reading a report from a late attempt. [Closing comment](https://github.com/mgd43b/plotroom/issues/393#issuecomment-7446591533)
- The [follow-up latency plan](plan-history/bug-a-check-on-an-actions-run-re-run-more-than-five-times-never-gets-its-junit-evidence-latency-plan.md) records the second build under this ticket.
