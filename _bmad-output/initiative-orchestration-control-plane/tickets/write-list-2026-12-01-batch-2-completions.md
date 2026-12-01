# Verified batch 2 completions (branch tree/batch-2-done)

Status: PUBLISHED 2026-12-01 under the standing tracker delegation for routine verified completions (see write-list-2026-11-23-local-mcp-completions.md, decision log).

## Tracker writes

Removed the backlog label, closed each issue as completed with a verification comment, and mirrored done.

| Entry | Issue |
|---|---|
| 9.9 | #279 |
| 9.10 | #280 |
| 9.11 | #281 |
| 9.12 | #282 |

## Verification

PR #290 merged at 81327dc with both Python checks, Merge gate, image, image-arm64 and helm green and all ten review threads resolved. The live integrated epic 2 witness then failed on its archived terminal facts. The fix in #291 merged at f89b4eb, and the witness passed on f89b4eb (run 46595365091), including the new merge-record GraphQL reads. Merger and auto-merge values on a recent live merge get their first real check in the working-day pilot (#110).

## Not closed

- #274 (2.23) waits on mgd43b's confirmation of the 1Password path (ask on #274).
