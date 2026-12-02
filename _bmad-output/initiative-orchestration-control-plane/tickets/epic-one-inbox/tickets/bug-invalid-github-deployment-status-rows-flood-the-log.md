---
id: 25
type: bug
title: "Invalid GitHub deployment status rows flood the log"
parent: epic-one-inbox
covers: [R9]
after: [11]
refined: false
hitl: false
risk: low
tracker_id: "323"
remote: "https://github.com/mgd43b/plotroom/issues/323"
tracker_status: backlog
---

# Invalid GitHub deployment status rows flood the log

## Description

A daemon polling a busy private repository logged 162 'GitHub deployment status row was invalid' warnings in bursts about 0.3 s apart across two runs, with no reason, so the log is loud and says nothing actionable. Found in the 0.2.1 trial (2026-12-02).

## Requirements

Verify: On a fixture with many invalid deployment status rows, each kind of invalid row is logged once per poll with the reason it was rejected and a count, and valid rows are still recorded.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/325
