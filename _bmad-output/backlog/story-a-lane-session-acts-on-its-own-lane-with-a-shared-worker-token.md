---
id: 19
type: story
title: "A lane session acts on its own lane with a shared worker token"
parent: none
covers: []
after: []
refined: false
hitl: false
risk: high
tracker_id: "375"
remote: "https://github.com/mgd43b/plotroom/issues/375"
tracker_status: backlog
---

# A lane session acts on its own lane with a shared worker token

## Description

In a project that adopts Plotroom, every lane session gets Plotroom from the repository's tracked MCP config. The Claude Code app starts MCP servers with the project's config, and Codex workers read the tracked `.codex/config.toml`. So every lane session connects with the same worker token (for example `worker:agent`), and two limits bite:

1. A worker holds only one lane (`start_lane` in `src/plotroom/core/lanes.py`: "worker already has a lane"), so the lanes cannot all register under the shared worker.
2. If the orchestrator registers each lane under its own worker, a lane session cannot act on its lane (claim, release, `lane_ready`, `pr_ci`, `ci_log`), because it does not hold that worker's token.

In a trial sprint this meant the orchestrator declared every lane and checklist itself, three Codex workers were blocked, and nothing per lane could be measured. The workaround, one token per lane wired into every launch, is fragile.

The goal is to keep one shared worker credential per project (AD-8's one token per project and role stays), and derive each session's lane from where the session works. As with the directory binding in #349, this identifies sessions to stop mistakes. It is not access control against a process of the same OS user that means harm.

## Measured client behavior

From the trial on 2026-12-04:
- **Codex desktop app** (codex-cli 0.173.0-alpha.4.1, 3 live sessions):
  - One app-server, with cwd `/`, hosts every session.
  - Each session has its own `plotroom connect` proxy whose own cwd is that session's worktree. All of them pass the same shared token.
  - The proxy starts about 2 s after the worktree is created, on a detached HEAD. The working branch is checked out 20 to 35 s later, and the proxy is not restarted.
- **Claude Code desktop app:**
  - The proxy's cwd is the main checkout for every session, worktree sessions included.
  - The worktree shows only as the cwd of the parent `claude` process.
- **Overrides:** `codex -c mcp_servers.plotroom.args=[...]` works per CLI launch. No per-session override was found in the Codex app.

## Requirements

Verify:

1. **The proxy reports where the session works.** The stdio proxy reports the session's working tree, its git worktree root, and its current branch. Today it already sends its directory (`x-plotroom-cwd`, #349).
   - It uses its own cwd. When that is the main checkout, it uses its parent process's cwd instead.
   - The branch is resolved per call, or re-reported when it changes, not once at start.
2. **The daemon binds the session to a lane.** On each call, the daemon matches the reported branch against the open lanes' `branch` or `branch_pattern`.
   - Only open lanes owned by the authenticated worker are candidates. The token's identity and role never change: a binding narrows what the session may do and never grants what the token does not.
   - If exactly one of those lanes matches, the session acts for that lane only.
   - These cases bind no lane: a detached HEAD, the default branch, a session that resolves only to the main checkout, a branch two lanes match, and a directory that cannot be read.
   - Unbound sessions keep the shared worker's read-only board tools.
3. **Worker tools are scoped to the bound lane.** Every lane-scoped worker command acts only on the bound lane: `claim`, `release`, `lane_ready`, `lane_update`, `checklist_done`, `deploy_report`, `run_report`, `pr_ci`, `ci_log`, and any other that takes or implies a lane. Tests show each one refuses a sibling lane's target and leaves it unchanged.
   - A call about another lane, or from an unbound session, is refused with a reason that names the binding (branch and lane, or why none was bound), never the token.
   - Orchestrator-only and clerk-only tools stay refused.
4. **Many lanes per worker.** The orchestrator can start many lanes under one worker when each is keyed by a distinct branch or branch pattern. Overlapping keys are refused at `lane_start`. Every path that today finds "the worker's lane" (for example `worker_lane`, and routing a budget stop through `_worker_owns_lane`) looks the lane up by id and confirms it is active and owned by the worker, so nothing reaches only the first of several lanes.
5. **Compatibility.** A per-lane worker token keeps working as today. A session that reports no working tree (an older client) may write to a lane only when its worker has exactly one active lane, as today. When its worker has several, the session is read-only until it reports a binding, and a refusal says so.
6. **Codex approvals.** The docs list the tool names a worker session needs, so a repository can pre-approve them in `.codex/config.toml` under `approval_policy = "never"`.
7. **Acceptance test.** Two sessions on different branches, both connected with the same worker token:
   - each claims, runs `lane_ready` and reads `pr_ci` and `ci_log` for its own lane only;
   - the other lane's calls, and the orchestrator-only tools, are refused.

   The test covers both client shapes above: the proxy's cwd is the worktree, and the proxy's cwd is the main checkout with the parent's cwd as the worktree.
8. **Docs.** `docs/tools.md` and `docs/running.md` describe the binding, the unbound cases, the rollout, and the limit. On the rollout: running proxies keep their version after a daemon upgrade, so clients need new pins and restarted sessions. On the limit: this identifies sessions; it does not stop a same-user process.

## References

- src/plotroom/core/lanes.py (`start_lane`), src/plotroom/core/roles.py, src/plotroom/adapters/mcp/proxy.py (`DIRECTORY_HEADER`), src/plotroom/adapters/mcp/server.py, src/plotroom/app/tokens.py (`within_binding`)
- related: #349 (token directory binding), #348 (worker reads its own PRs' CI)
- architecture: AD-8 (one token per project and role)
- requested by a trial project's orchestrator, 2026-12-04, for its next sprint

## Notes

- Not measured: a Codex app session outside a worktree, subagents' proxies, Codex cloud, either app's CLI from a worktree, and Linux.
- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "Yes, file and build".
