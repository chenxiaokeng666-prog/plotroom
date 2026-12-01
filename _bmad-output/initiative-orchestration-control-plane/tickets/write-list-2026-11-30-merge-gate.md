# Write-list: tree pass 2026-11-30, the Merge gate job (branch tree/merge-gate-ticket)

Status: PUBLISHED 2026-11-30 on mgd43b's go-ahead "Yes, publish" as #286, with its parent and blocked-by relation, checked on GitHub.

Source: PR 284 stays BLOCKED after a later push because Kody posts no "Kody Code Review" check on later heads. mgd43b in the batch 1 lane: "we should fix this", then "start a session"; the lane's session is building the job and waits for this issue's number.

Summary: 1 new issue, 1 parent link, 1 blocked-by relation, no body edits, no comments, nothing closed.

## Creates (milestone "Orchestration control plane"; no assignee)
| # | Entry | Type | Title | Parent | Blocked by | Labels |
|---|---|---|---|---|---|---|
| 1 | 4.25 | bug | Merge gate job accepts a one-time Kody review for the whole PR | #4 | #141 | bug, backlog, risk:medium, hitl |

## Not on this list, on purpose
- The required-check swap ("Kody Code Review" to "Merge gate") is a repository setting for mgd43b after the job merges; it is in the ticket's Notes.
