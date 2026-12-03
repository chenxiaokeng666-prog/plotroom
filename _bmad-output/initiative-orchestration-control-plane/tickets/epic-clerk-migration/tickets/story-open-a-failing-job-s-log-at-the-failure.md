---
id: 15
type: story
title: "Open a failing job's log at the failure"
parent: epic-clerk-migration
covers: [R5]
after: [14]
hitl: false
risk: low
tracker_id: "306"
remote: "https://github.com/mgd43b/plotroom/issues/306"
tracker_status: in-progress
---

# Open a failing job's log at the failure

## Description

ci_log pages a kept job log 90 lines at a time from the start, so finding a failure in a 1,200-line log means paging through it. ci_log can start at the failing step or the first error line, and the main_red item names the root-cause job and its failing tests where the logs show them. Found in a trial of 0.1.2 on a private repository (2026-12-01).

## Requirements

Verify: On a fixture 1,200-line job log, ci_log returns the page holding the first error line in one call. For a fixture run with 11 failing jobs whose logs identify one root-cause job and its failing tests, the main_red item names that root-cause job and those test ids, as well as each listed job's failing step.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/309
- Live check: 2026-12-03 on 0.2.4, same run as #305. `failure_offset` was right for pytest and a plain script job. For a node:test job it pointed at passing lines about 40 lines before the first failure line, and for a Playwright-reporter job the kept log held only the last 61 lines, so the failing-spec lines were not kept at all. Still open: recognize those reporters' failure lines, and keep the log around the first failure rather than only the tail.
