---
id: 67
type: bug
title: "Clerk import silently drops the open PRs under an Open PRs heading with closing hashes"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "462"
remote: "https://github.com/mgd43b/plotroom/issues/462"
tracker_status: backlog
---

# Clerk import silently drops the open PRs under an Open PRs heading with closing hashes

## Description

`plotroom import` reads the clerk's ledger. `## Open PRs ##` is a valid Markdown heading, and the parser's ambiguity check treats it as the Open PRs table, but the import itself only recognizes the heading without closing hashes. The command submits the skip list and omits every open PR row, with no error.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Copy the checked-in clerk ledger fixture and change only `## Open PRs` to `## Open PRs ##`.
2. Parse it for import.

Actual: an empty PR list and the two skips (44, 45), with no error. The unchanged fixture gives PRs 41, 42 and 43.

Expected: PRs 41, 42 and 43 are imported, or the import is refused with a reason.

Reproduced on main `9a98895` in a unit test: `assert [] == [41, 42, 43]`.

## Cause Hypothesis

The ambiguity check matches the Open PRs heading with optional closing hashes; the import loop compares the heading text exactly. A comment from the change that added the check says the decorated heading changes no import, which is the gap.

## Acceptance Criteria

1. **The decorated heading imports its rows**
   **Given** a clerk ledger whose Open PRs heading has closing hashes
   **When** it is imported
   **Then** its open PR rows are imported as they are under the plain heading
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the rows are already imported, with the evidence recorded in Notes; this supersedes 1 and 2

## Boundaries

- Two Open PRs tables are still refused as ambiguous.

## References

- parent — none
- Requirement — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/tickets/story-plotroom-import-loads-the-clerk-s-ledger.md, Requirements
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Clerk import silently drops open PRs under a valid Markdown heading"

## Notes

- Code locations, for the builder: `_sections` and the import loop in `src/plotroom/app/clerk_import.py`.
- Risk: low, because one parser branch.
