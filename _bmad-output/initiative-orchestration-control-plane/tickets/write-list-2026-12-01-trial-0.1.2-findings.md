# Write-list: findings from the 0.1.2 trial (branch tree/trial-0.1.2-findings)

Status: PUBLISHED 2026-12-01 on mgd43b's go-ahead "Yes, publish": #305 (9.14), #306 (9.15), #307 (2.24) and #308 (backlog 3), with relations and the #110, #112 and #283 body edits, each checked on GitHub.

Source: a rerun of the trial on 0.1.2 (the PyPI wheel) on a private repository, 2026-12-01.

## Creates
| # | Entry | Type | Title | Parent | Blocked by | Labels |
|---|---|---|---|---|---|---|
| 1 | 9.14 | bug | Red-main excerpts show post-job cleanup instead of the failure | #9 | #281 | bug, backlog, risk:medium, P2 |
| 2 | 9.15 | story | Open a failing job's log at the failure | #9 | new 9.14 | story, backlog, risk:low |
| 3 | 2.24 | bug | After a restart the merge gate is stale until the first walk, and old merge facts fill slowly | #2 | #273 | bug, backlog, risk:low |
| 4 | backlog 3 | bug | lane_ready refusal hides that the projection is behind | none | none | bug, backlog, risk:low, P3 |

Milestone "Orchestration control plane" for 1-3; none for 4.

## Relations
- #110 (9.3, the pilot) also blocked by new 9.14.
- #112 (9.5, epic 9's sweep) also blocked by new 9.14 and new 9.15.

## Body edits
| Issue | What changed |
|---|---|
| #110 | `after` gains 14 |
| #112 | `after` gains 14 and 15 |
| #283 | Notes: document how flake candidates treat CI policy jobs (annotations under `.github/` never count; `ignore_checks` covers a PR job's other unchanged-path candidates; same-head fail-then-pass candidates ignore it) |

## Already done (verified completions, standing delegation)
- #274 closed as completed: the live 1Password check passed in the trial (one approval per start, no wrapper).
- #279: live evidence comment added (merger, merge commit and auto-merge matched GitHub on three real merges).
- #299, #300 and #301 closed as completed: built in #303 (merged at 8c9ecf2), main CI green on 8c9ecf2 (run 46690728879); their live check is the next release.
