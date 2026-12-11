---
id: 61
type: bug
title: "The GitHub Issues mirror offers a blocked BMad ticket as ready"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "456"
remote: "https://github.com/mgd43b/plotroom/issues/456"
tracker_status: backlog
---

# The GitHub Issues mirror offers a blocked BMad ticket as ready

## Description

A project whose work items come from GitHub Issues reads readiness from the BMad metadata in each issue body. BMad's own `tickets.py next` treats a ticket whose metadata has `blocked_at` (or `status: blocked`) as blocked, but the Issues mirror reads only the refinement flag. It offers the blocked ticket for assignment, while BMad's ready list leaves it out.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Publish two backlog tickets with no prerequisites. Ticket 1's metadata carries `blocked_at: 2026-12-10`; ticket 2's does not.
2. Compare `tickets.py next --synced` with the Issues mirror's ready items.

Actual: BMad lists ticket 1 as blocked and offers only ticket 2; the mirror offers both.

Expected: the mirror offers only ticket 2.

Reproduced on main `9a98895` in a unit test with synthetic ticket and issue data.

## Cause Hypothesis

The issue-body metadata check reads only `refined` and ignores the blocked fields that BMad's readiness honors.

## Acceptance Criteria

1. **A blocked ticket is not offered**
   **Given** an issue whose BMad metadata has `blocked_at` or `status: blocked`
   **When** the mirror lists ready items
   **Then** the issue is not among them, matching `tickets.py next`
2. **An unblocked ticket is still offered**
   **Given** a ready issue whose metadata has no blocked fields
   **When** the mirror lists ready items
   **Then** it is among them
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The GitHub Issues mirror offers a blocked BMad ticket as ready"
- Requirement — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/tickets/story-work-items-from-github-issues.md, Requirements
- GitHub Issues source — docs/features.md, "Local GitHub reads"

## Notes

- Assumption: P3 rather than the report's Medium: BMad keeps blocked fields in the plan file, which is never published, so the case needs `blocked_at` in a leaf's own front matter. `tickets.py` honors it there, so the mirror should too.
- Code locations, for the builder: `_body_allows_start` in `src/plotroom/adapters/work_items_github_issues.py`.
- Risk: low, because a wrong check only changes which ticket is offered.
