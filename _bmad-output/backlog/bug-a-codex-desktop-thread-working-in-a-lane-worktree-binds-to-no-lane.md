---
id: 27
type: bug
title: "A Codex desktop thread working in a lane worktree binds to no lane"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "388"
remote: "https://github.com/mgd43b/plotroom/issues/388"
tracker_status: backlog
---

# A Codex desktop thread working in a lane worktree binds to no lane

## Description

A session is bound to a lane through the checkout its stdio proxy reports: the proxy's own working directory, or its parent's when the proxy runs in the main checkout (`src/plotroom/adapters/mcp/checkout.py`, `session_checkout`). The Codex desktop app starts each thread's proxy in the app's own per-thread worktree, on a detached `HEAD`, and its app server runs in `/`. A thread that does its work in a lane's existing worktree through a per-command working directory does not move the proxy, so its writes are refused with "this session is bound to no lane: its worktree at ... has a detached HEAD".

Seen live on 0.4.1 in a private consumer repository on 2026-12-04: four of five resumed desktop threads were refused on `claim` and `lane_ready`, and the fifth's proxy was in the same state. The same requests were accepted through a second proxy started by hand in the lane worktree. `codex exec -C <worktree>` lanes bind correctly. `docs/running.md` says "Codex starts the proxy there", which holds for `codex exec -C` but not for a desktop thread working elsewhere.

## Acceptance Criteria

1. **A session can name the worktree it works in**
   **Given** a stdio session whose proxy runs in a detached or unrelated checkout
   **When** the session names a directory as its worktree
   **Then** the proxy resolves that directory on its own machine with the same rules as its own directory (a linked worktree of the same repository, on a branch) and reports it, and later calls bind as if the proxy ran there
2. **Naming a worktree never grants anything**
   **Given** a named directory that is not a linked worktree of the configured repository, is on a detached `HEAD` or the default branch, or matches none or two of the worker's lanes
   **When** the session writes
   **Then** the write is refused with the same reasons as today, and a lane of another worker is never bound
3. **The named worktree follows the session, not the process**
   **Given** two sessions of one worker on one daemon
   **When** one names a worktree
   **Then** the other session's binding does not change, and nothing is cached across a branch switch
4. **Remote and older clients are unchanged**
   **Given** a proxy talking to a remote endpoint, a direct HTTP caller, or a pre-0.4.0 proxy
   **When** it calls as before
   **Then** it is allowed and refused exactly as before
5. **The docs describe desktop threads**
   **Given** `docs/running.md`
   **When** a reader sets up Codex desktop threads
   **Then** it says where the desktop app starts the proxy, how a thread names its lane worktree, and the by-hand second-proxy workaround for older versions

## References

- src/plotroom/adapters/mcp/checkout.py
- src/plotroom/adapters/mcp/proxy.py
- src/plotroom/core/lane_binding.py
- docs/running.md
- found in a trial on 0.4.1, 2026-12-04

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "file, then i want to you to creatae some codex sessions gpt-6.2-sol-high to code it".
