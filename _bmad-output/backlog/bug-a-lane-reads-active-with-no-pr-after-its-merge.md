---
id: 23
type: bug
title: "After a merge a lane looks unmerged, keeps its unrouted notice and may get no archive proposal"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "382"
remote: "https://github.com/mgd43b/plotroom/issues/382"
tracker_status: backlog
---

# After a merge a lane looks unmerged, keeps its unrouted notice and may get no archive proposal

## Description

After a lane's pull request merges, the lane reads `active` with no pull request, so it looks unmerged while its post-merge checklist is still open. A `lane_merge_unrouted` item stays open after the lane is archived. A shared worker has no route that reaches one lane, so its merges always end in that item. From the code, a merge with no pending checklist proposes no archive; closing the last checklist step does.

## Reproduction

1. Start a lane, report it ready with a checklist, and merge its pull request.
2. Read the lane: `active`, no pull request, nothing saying it merged.
3. With a worker that has no route, archive the lane: the `lane_merge_unrouted` item stays.
4. Repeat without a checklist: no archive proposal appears.

## Cause Hypothesis

`refresh_ready_lanes` in `src/plotroom/core/lanes.py` clears the lane's pull request on a merge and records nothing in its place. Nothing closes a lane's notice items when it is archived. `src/plotroom/core/lane_merge_notice.py` addresses a route by worker only.

## Acceptance Criteria

1. **A merged lane with a checklist says so**
   **Given** a lane whose pull request merged with a checklist
   **When** the board is read
   **Then** it names the merged pull request while the lane holds that checklist
2. **Archiving closes its notices**
   **Given** open merge notices of a lane
   **When** the lane is archived
   **Then** they close; notices left by an earlier version for archived lanes close on the next tick
3. **A shared worker's lane can be told**
   **Given** a worker with no route that is shared or holds several lanes
   **When** a lane's pull request merges
   **Then** the notice is an item of that worker naming the lane, which that lane's session reads and acknowledges
4. **A merge with no checklist proposes archive**
   **Given** a lane with no checklist and no dropped-checklist item
   **When** its pull request merges
   **Then** an archive proposal opens
5. **Tests and docs**
   **Given** the test suite and the docs
   **When** a reader looks up merge notices
   **Then** tests that fail before the fix cover 1 to 4, and the docs describe them

## References

- src/plotroom/core/lanes.py, src/plotroom/core/lane_merge_notice.py, src/plotroom/core/merge_controller.py
- docs/lane-merge-notices.md
- found in a trial on 0.4.0, 2026-12-04

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
- Decision: the lane keeps its stored states; the merge is an added `merged_pr` field, read from the lane's active checklist. A lane with no checklist gets the archive proposal of criterion 4 instead.
