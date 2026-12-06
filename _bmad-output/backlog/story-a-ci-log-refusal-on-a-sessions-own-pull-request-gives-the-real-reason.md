---
id: 28
type: story
title: "A ci_log refusal on a session's own pull request gives the real reason"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "389"
remote: "https://github.com/mgd43b/plotroom/issues/389"
tracker_status: done
---

# A ci_log refusal on a session's own pull request gives the real reason

## Description

`ci_log` serves the log of a failed or timed-out job on a worker's own pull request. When a lane asks for a job on its own pull request that is not served, because the job was canceled, its check is in `ignore_checks`, or the head's checks have not been re-read since it finished, the refusal is the ownership one: "a worker may read the CI of its own pull requests only: this session is bound to lane X by its branch Y, so it may read that lane's pull requests only" (`src/plotroom/core/worker_ci.py`, `WORKER_CI_REFUSAL`). A lane read that as a broken binding. Seen live on 0.4.1 in a private consumer repository on 2026-12-04, on a canceled job and on an ignored failed job read 13 s after it finished.

## Acceptance Criteria

1. **A job on the session's own pull request is refused with its real reason**
   **Given** a session allowed to read a pull request's CI
   **When** it asks for a job on that pull request that is canceled or otherwise not failed, is an ignored check, or is not recorded yet
   **Then** the refusal says which, and for a job not recorded yet that it may be asked again after the next read
2. **Nothing more is disclosed to anyone else**
   **Given** a session not allowed to read the pull request
   **When** it asks for any job on it
   **Then** the refusal is the ownership one, as today, and does not say whether the job exists or what state it is in
3. **What is served does not change**
   **Given** any session and job
   **When** it calls `ci_log`
   **Then** exactly the logs served before are served, and `docs/tools.md` lists the refusals

## References

- src/plotroom/core/worker_ci.py
- docs/tools.md
- found in a trial on 0.4.1, 2026-12-04

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "file, then i want to you to creatae some codex sessions gpt-6.2-sol-high to code it".
- Decision, 2026-12-05: Criterion 1's "not recorded yet" case means the check is recorded and the job is still unfinished. `ci_log` then asks the caller to try again after the next GitHub read. An unknown job ID keeps the ownership refusal. Unit tests cover the recorded but unfinished case. [Closing comment](https://github.com/mgd43b/plotroom/issues/389#issuecomment-7430278353)
