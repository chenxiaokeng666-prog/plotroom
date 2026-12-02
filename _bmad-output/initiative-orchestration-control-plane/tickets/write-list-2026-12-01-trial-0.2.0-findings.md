# Write-list: findings from the 0.2.0 trial (branch tree/trial-0.2.0-findings)

Status: PUBLISHED 2026-12-01 on mgd43b's go-ahead "Yes, file and fix": 4.27 as #315 and 4.28 as #316, with parents and blocked-by relations, and #278 also blocked by #315. Each checked on GitHub.

| Entry | Type | Title | Parent | Blocked by | Labels |
|---|---|---|---|---|---|
| 4.27 | bug | merge_gate flaps between pending and stale on an open PR | #4 | #70, #307 | bug, backlog, risk:high, P1 |
| 4.28 | bug | A gate job retried on the same head still becomes a flake candidate | #4 | #276 | bug, backlog, risk:low, P3 |

Milestone "Orchestration control plane". 4.27 is the main blocker for the live MERGE check (#278) and the working-day pilot (#110).
