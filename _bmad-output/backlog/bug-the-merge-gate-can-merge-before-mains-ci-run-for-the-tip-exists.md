---
id: 32
type: bug
title: "The merge gate can say merge before main's CI run for the tip exists"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "398"
remote: "https://github.com/mgd43b/plotroom/issues/398"
tracker_status: done
---

# The merge gate can say merge before main's CI run for the tip exists

## Description

With `wait_for_main_tip` on (#383), the merge gate refuses with `main_tip_unfinished` while the configured workflow has a queued or running run for main's tip. `docs/features.md` says: "A tip with no run at all is not waited for: it may be a commit CI never runs on."

Some repositories dispatch main CI after the merge rather than at once. In a trial on 0.4.1/0.4.2, the configured workflow's run was created 25 to 77 s after the merge commit (median 38 s, over 13 runs). In one case:
- the poll read main CI 6 s before the tip's run existed, while another workflow's run on the new tip was already stored;
- about 80 s after that read, the controller stored MERGE for an open pull request from it;
- the verdict stood about 3.6 minutes, with a merge-ready item open, until the next main read replaced it with `main_tip_unfinished`.

No merge followed that time, but a controller that merges could have merged onto an unverified tip.

## Acceptance Criteria

1. **A new tip waits for its run to appear**
   **Given** `wait_for_main_tip` is on, main's tip changed less than a configurable grace period ago, and the configured workflow has no run for the tip yet
   **When** the merge gate judges a pull request that would otherwise merge
   **Then** it refuses with `main_tip_unfinished` and says no run has started for the tip yet
2. **A tip CI never runs on is not waited for**
   **Given** the same, but the grace period has passed with no run for the tip
   **When** the merge gate judges
   **Then** the verdict is what it is today
3. **A verdict does not outlive its read**
   **Given** `wait_for_main_tip` is on and the main CI read a verdict would use is older than the grace period
   **When** the controller stores a MERGE verdict
   **Then** it reads main CI again first, or does not store MERGE from the old read
4. **The default is unchanged**
   **Given** `wait_for_main_tip` is not set
   **When** the same evidence is judged
   **Then** the verdict is what it is today
5. **Tests and docs**
   **Given** the test suite and the merge-gate docs
   **When** a reader looks up `wait_for_main_tip`
   **Then** tests that fail before the fix cover 1 to 4, and the docs state the grace period, its default and the dispatch gap it covers

## References

- src/plotroom/core/merge_gate.py
- src/plotroom/app/config.py
- docs/features.md
- related: #383
- found in a trial on 0.4.1/0.4.2, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all three". This changes the documented rule that a tip with no run is not waited for, within the grace period only.
- How the tip's change time is known (the merge commit's committer time, or when Plotroom first saw the tip) is the build's choice; say which in the PR.
- Verification scope, 2026-12-05: The trial verified the dispatch wait after Plotroom observed the new tip. One `MERGE` verdict during a dispatch gap used a main read from before the merge. Separating dispatch wait from main CI evidence age and documenting the default moved to #405. [Closing comment](https://github.com/mgd43b/plotroom/issues/398#issuecomment-7441388571)
