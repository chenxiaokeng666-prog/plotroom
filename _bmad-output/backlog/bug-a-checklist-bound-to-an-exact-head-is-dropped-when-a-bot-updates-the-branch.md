---
id: 17
type: bug
title: "A checklist bound to an exact head is dropped when a bot updates the branch"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "364"
remote: "https://github.com/mgd43b/plotroom/issues/364"
tracker_status: backlog
---

# A checklist bound to an exact head is dropped when a bot updates the branch

## Description

On 0.3.1, a lane's post-merge checklist, declared with `lane_ready` on a PR's exact head, disappears when that PR's head changes. In a repository whose ruleset requires branches to be up to date, an armed PR gets a merge commit from an update-behind workflow after every push to `main`. So each armed PR loses its checklist shortly before it merges, and nothing reports it. This repository works the same way (`update-behind.yml`).

## Reproduction

Seen 2026-12-04 on a private repository:
1. A checklist was declared with `lane_ready` on a PR at head A.
2. A workflow merged `main` into the branch, making head B (a bot's merge commit, with no code change from the lane).
3. `snapshot(lane=...)` then showed the lane `active` at head B with no `checklist` field. The post-merge steps were gone until the orchestrator declared them again.

Expected: a head change made only by merging the default branch into the PR carries the checklist forward. At the least, a dropped checklist is an open item that names the lane, so it is not lost silently. A new push from the lane itself can keep today's behavior, where a new head needs a new declaration.

## Cause Hypothesis

`refresh_ready_lanes` in `src/plotroom/core/lanes.py` invalidates a pending checklist whenever the projected PR no longer matches the checklist's head (`checklist.matches(projected)`), and sets the lane back to `active`. It does not look at how the head moved, and it raises no item.

## Acceptance Criteria

1. **A default-branch merge carries the checklist forward**
   **Given** a pending checklist on a PR at head A
   **When** the PR's head becomes B, where B is a merge commit whose parents are A and a commit on the default branch, and B adds no change beyond that merge
   **Then** the checklist stays pending, now bound to B, and the lane stays `ready`
2. **Any other head change is reported**
   **Given** a pending checklist on a PR at head A
   **When** the head moves in any other way (a new push from the lane, a rebase, a force-push)
   **Then** the checklist is invalidated as today, and an attention item for the orchestrator names the lane, the PR and the dropped steps
3. **Nothing is lost silently**
   **Given** a checklist that cannot be carried forward because the merge commit cannot be read
   **When** the lane is refreshed
   **Then** it is treated as in 2, not dropped without an item
4. **Tests and docs**
   **Given** the test suite and `docs/tools.md`
   **When** a reader looks up `lane_ready`
   **Then** tests cover 1 to 3, and the docs say which head changes keep a checklist

## References

- src/plotroom/core/lanes.py (`refresh_ready_lanes`), src/plotroom/core/checklists.py (`invalidate_checklist`)
- update-behind: .github/workflows/update-behind.yml, scripts/update_behind.sh

## Notes

- Filed first as a bare issue on 2026-12-04 from the 0.3.1 trial; the ticket was added later. Its text mirrors the original issue.
- Decision: 2026-12-04, added to the backlog on mgd43b's go-ahead: "Yes, add it".
