# Write-list: tree pass 2026-11-30, findings from the 0.1.1 trial (branch tree/trial-findings)

Status: PUBLISHED 2026-11-30 on mgd43b's go-ahead "Yes, publish". Created #271-#283 in the order below, then parents, blocked-by relations and the #2, #9, #110 and #112 body edits; each checked on GitHub afterward.

Source: a trial of Plotroom 0.1.1 on a private repository, reported 2026-11-30 and checked against the code on main fa26935.
mgd43b's decisions, recorded in epic 2's and epic 9's Notes: "Allow classic token" (R2), "Plan it now" (R12), "Add to epic 9" (R3-R6).

Summary: 13 new issues, 4 body edits, 13 parent links, 39 blocked-by relations, no label changes on existing issues, no comments, nothing closed.

## Creates (in this order; milestone "Orchestration control plane"; no assignee)
| # | Entry | Type | Title | Parent | Blocked by | Labels |
|---|---|---|---|---|---|---|
| 1 | 2.20 | bug | A refused GitHub read is easy to miss and does not say why | #2 | #29 | bug, backlog, risk:medium |
| 2 | 2.21 | bug | Recently merged PRs wait a long time for their merge commit | #2 | #29 | bug, backlog, risk:low |
| 3 | 2.22 | bug | The first poll of a busy repository floods the board and shows no progress | #2 | #29 | bug, backlog, risk:medium |
| 4 | 2.23 | story | Name the GitHub credential by a secret-manager reference | #2 | #29, #39 | story, backlog, risk:medium, hitl |
| 5 | 4.21 | bug | Overlap stays unreadable when main is far past a PR's merge base | #4 | #70 | bug, backlog, risk:high |
| 6 | 4.22 | bug | A CI policy job's refusal is reported as a flake candidate | #4 | #65 | bug, backlog, risk:low |
| 7 | 4.23 | bug | merge_refusal items open and close repeatedly for one open PR | #4 | #71 | bug, backlog, risk:low |
| 8 | 4.24 | story | A live MERGE verdict on a private repository | #4 | new 4.21, new 4.22, new 4.23, new 2.20 | story, backlog, risk:medium, hitl |
| 9 | 9.9 | story | Merge records with the merger and auto-merge | #9 | new 2.21 | story, backlog, risk:low |
| 10 | 9.10 | story | One call lists the project's PRs | #9 | new 9.9 | story, backlog, risk:low |
| 11 | 9.11 | story | A red main reports its failing jobs with log excerpts | #9 | #66 | story, backlog, risk:medium |
| 12 | 9.12 | story | Tell a lane its PR merged | #9 | #59, #60, new 9.9 | story, backlog, risk:medium |
| 13 | 9.13 | story | Setup and client documentation from the 0.1.1 trial | #9 | new 9.9, new 9.10, new 9.11, new 9.12, new 2.20, new 2.21, new 2.22, new 2.23, new 4.21, new 4.22, new 4.23 | story, backlog, risk:low, hitl |

## Body edits (each read first: all match main's files today)
| Issue | File | What changed |
|---|---|---|
| #2 | epic 2 | R2 amended (classic token or GitHub App for a private repository); R12 added (secret-manager reference); three Decision lines |
| #9 | epic 9 | R3-R6 added (merge records, one PR listing, red-main reports, telling a lane its PR merged); one Decision line |
| #110 | 9.3 | `after` gains 9.9-9.13 (#279-#283) |
| #112 | 9.5 | `after` gains 9.9-9.13 (#279-#283) |


## Relations
- Each new issue: parent is its epic's issue (#2, #4 or #9).
- #110 (9.3) blocked by new 9.9, new 9.10, new 9.11, new 9.12, new 9.13
- #112 (9.5) blocked by new 9.9, new 9.10, new 9.11, new 9.12, new 9.13

## Build batches (one Sonnet 5.5 high-effort worker and one PR per batch, per mgd43b)
1. GitHub projection and gate: 2.20, 2.21, 2.22, 4.21, 4.22, 4.23.
2. Clerk parity and credentials: 9.9, 9.10, 9.11, 9.12, 2.23 (2.23 has a hitl step: a person's password manager).
3. Docs and live check: 9.13, then 4.24 (hitl: a private test repository).

## Not on this list, on purpose
- #67 (4.3) and #110 (9.3) stay with mgd43b as before.
- Epics #2 and #4 stay open until their new entries are done.

## Follow-up from review (2026-11-30)
- 9.3 (#110) also waits on 4.24 (#278), the live MERGE verdict, since the pilot relies on MERGE items. Published 2026-11-30 on mgd43b's go-ahead "Yes, publish": #110 blocked by #278 and its body edited, both checked on GitHub.
