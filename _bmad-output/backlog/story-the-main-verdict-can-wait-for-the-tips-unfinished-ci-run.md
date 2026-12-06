---
id: 24
type: story
title: "The merge gate can refuse while the tip's main CI run is unfinished"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "383"
remote: "https://github.com/mgd43b/plotroom/issues/383"
tracker_status: done
---

# The merge gate can refuse while the tip's main CI run is unfinished

## Description

The main verdict reads completed runs only, so while the tip commit's main CI run is queued or running, the previous commit's success reads green. In a trial on 0.4.0 a MERGE verdict was given while the tip run was unfinished, from main evidence read after the run was queued. A project should be able to have the gate wait.

## Acceptance Criteria

1. **The setting refuses**
   **Given** the new setting is on and the configured workflow has a queued or running run for main's tip, first attempt or rerun
   **When** the merge gate judges a pull request that would otherwise merge
   **Then** it refuses and names the unfinished run
2. **The default is unchanged**
   **Given** the setting is not set
   **When** the same evidence is judged
   **Then** the verdict is what it is today
3. **Other readers are unchanged**
   **Given** the setting is on
   **When** a push to main is still running
   **Then** no red-main or unverified-main item opens or clears because of it, and no merge refusal item opens for this passing state
4. **A red main still reads red**
   **Given** the setting is on and main is red
   **When** the gate judges
   **Then** the reason is the red main, and the fix label works as today
5. **Tests and docs**
   **Given** the test suite and the merge-gate docs
   **When** a reader looks up the setting
   **Then** tests cover 1 to 4 and the docs describe it

## References

- src/plotroom/core/merge_gate.py (`determine_main_verdict`), src/plotroom/adapters/github/ci.py (`fetch_main_ci`)
- found in a trial on 0.4.0, 2026-12-04

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
- Decision: off by default. On, a repository that merges often has an unfinished tip run most of the time, so turning it on for everyone would slow merges that are accepted today.
- Assumption: a tip with no run at all is not waited for; it may be a commit CI never runs on.
- Verification scope, 2026-12-05: This ticket waited for an unfinished run once it existed. The trial saw a stored `MERGE` verdict before dispatch and no merge followed. Ticket #398 covered the dispatch gap separately. [Closing comment](https://github.com/mgd43b/plotroom/issues/383#issuecomment-7432244531)
