---
id: 26
type: story
title: "A refused write from a session with no binding report says to restart the session"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "385"
remote: "https://github.com/mgd43b/plotroom/issues/385"
tracker_status: backlog
---

# A refused write from a session with no binding report says to restart the session

## Description

A session started with an older proxy reports no working tree, and its write is correctly refused with "reports no working tree ... read-only until it reports a binding". The message does not say what to do. It should say the client is probably older than 0.4.0 and the session should be restarted.

## Acceptance Criteria

1. **The refusal says what to do**
   **Given** a session that reports no working tree, of a worker with several lanes
   **When** it attempts a write
   **Then** the refusal also says it is probably a pre-0.4.0 client and to restart the session
2. **What is refused does not change**
   **Given** the same session
   **When** it reads or writes
   **Then** exactly what was allowed and refused before still is

## References

- src/plotroom/core/lane_binding.py
- found in a trial on 0.4.0, 2026-12-04

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
