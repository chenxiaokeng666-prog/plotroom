# Verified batch 1 completions (branch tree/batch-1-done)

Status: PUBLISHED 2026-11-30 under the standing tracker delegation for routine verified completions (see write-list-2026-11-23-local-mcp-completions.md, decision log).

## Tracker writes

Removed the backlog label, closed each issue as completed with a verification comment, and mirrored done.

| Entry | Issue |
|---|---|
| 2.20 | #271 |
| 2.21 | #272 |
| 2.22 | #273 |
| 4.21 | #275 |
| 4.22 | #276 |
| 4.23 | #277 |

## Verification

PR #284 merged at 5dff137 after CI passed on its head e48c9b8 with all ten review threads answered and resolved. Each ticket has its plan and a Built reference to #284. Main CI passed on 9d9ebb0 (run 46569689069): both Python jobs over the full suite, helm, image and image-arm64.

## Held

- #286's body: this branch adds a Decision line to its Notes (the ruleset file and `docs/auto-merge.md`). The body edit waits for the Merge gate lane's Built note so both land in one edit, on mgd43b's go-ahead.
