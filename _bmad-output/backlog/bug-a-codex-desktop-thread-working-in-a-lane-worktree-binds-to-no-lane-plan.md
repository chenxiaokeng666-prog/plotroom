---
title: 'Let a Codex desktop thread name its lane worktree'
type: bugfix
ticket: 27
created: '2026-12-04'
status: built
baseline_revision: 'dd804427613f2070b6902ea82e4e4a7d0402fc79'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['{project-root}/AGENTS.md', '{project-root}/CONTRIBUTING.md', '{project-root}/_bmad-output/backlog/bug-a-codex-desktop-thread-working-in-a-lane-worktree-binds-to-no-lane.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

Codex desktop can start the stdio proxy in a detached worktree while the thread works in a lane checkout elsewhere. Let the thread select its working directory with a discoverable local MCP tool. A tool call works without relying on client support for MCP roots and keeps setup local to the thread.

## Boundaries & Constraints

Use only the owning worktree and branch. Leave the live daemon and local user configuration alone. The daemon still decides lane scope from the authenticated worker and the existing checkout report. Preserve the actual process directory in the token-binding header. Keep direct HTTP, remote endpoints, and old clients on their existing paths. This implementation step ends before commits and remote operations.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected behavior |
|---|---|---|
| Desktop | A detached proxy names a linked lane worktree in its repository | Subsequent calls use that lane |
| Unrelated launch | Proxy is in another repository and has an explicit repository root | A worktree sharing that root's Git common directory binds |
| Invalid checkout | Main checkout, non-repo, missing directory, or a linked worktree of another repository on a matching branch | Writes are refused after selection, including after a previously valid selection |
| Lane refusal | Named worktree is detached, on default, unmatched, belongs to another worker, or matches two lanes | Existing daemon refusal rules apply |
| Scope and freshness | Two proxies use one token and one selects a worktree that switches branches | Peer keeps its binding. Next call sees the selected worktree's new branch |
| Compatibility | Remote proxy or direct HTTP client calls normally | No local tool advertised and prior permissions preserved |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/mcp/checkout.py` owns Git file resolution. Compare canonical common Git directories with the proxy's checkout or the explicit repository root. Reuse the existing report states, including unreadable for foreign linked worktrees.
- `src/plotroom/adapters/mcp/proxy.py` owns discovery relay, dispatch ordering, and credentialed local headers. Keep the pathname per proxy instance and capture it when dispatching each request, including retries. Resolve Git state afresh. Reuse ordinary MCP list results and tool content. Keep the token-binding header independent.
- `src/plotroom/app/cli.py` constructs both proxy modes. Add optional `--repository-root` to anchor repository identity for a proxy launched outside the lane repository.
- `src/plotroom/core/lane_binding.py` already checks default and matching branches within the worker's own open lanes. Reuse it unchanged.

## Tasks & Acceptance

- [x] `tests/test_lane_sessions.py` uses real Git, proxy sessions and a temporary daemon. Cover the matrix with claims and lane readiness. Reuse or extend its fixture for refusals and session independence.
- [x] `tests/test_transport_contract.py` and `tests/test_session_checkout.py` cover tool discovery across protocol eras and transport compatibility. Add new assertions before implementation and run them red. Existing headerless tests in `tests/test_lane_binding.py` cover direct HTTP and pre-0.4.0 behavior.
- [x] `src/plotroom/adapters/mcp/{checkout,proxy}.py` and `src/plotroom/app/cli.py` implement the tool and repository anchor. Accept an absolute directory through `session_worktree(directory)`. Advertise it only on successful local credentialed tool discovery. Unknown or malformed RPC messages retain existing handling.
- [x] `docs/running.md` describes desktop startup, selection, repository anchoring, and the older second-proxy workaround. Distinguish the 0.4.0 checkout-report cutoff from the desktop tool rollout.

Given an independently started Desktop proxy and an absolute path in the correct repository, when the thread selects it and sends a valid write, then the daemon recognizes the lane exactly as it would for a proxy launched there. Given a scoped worker, when the named worktree is invalid or the branch cannot select one of that worker's lanes, then the daemon refuses its write.

## Implementation Notes

- The test-first run reproduced missing selection and discovery before the proxy change.
- The proxy appends the local tool to the first successful listing page. Requests capture the
  selection at dispatch and re-read Git state on each forward, including a connection retry.
- The full suite passed 2,929 tests after the daemon permission matrix was limited to daemon
  tools. Ruff lint and format, dependency checks, and Pyright passed.
- The full suite passed all 2,929 tests again after the review patch. Ruff lint and format,
  dependency checks, and Pyright passed on that revision.

## Plan Change Log

## Review Triage Log

Quick review found one low-severity defect. No high, medium, false, or unverified findings.

| Finding | Verdict and route | Evidence and disposition |
|---|---|---|
| Modern selection could bypass envelope validation | Low, patch | A call missing client capabilities changed the selection even though the SDK rejects that envelope. The proxy now forwards the rejected request unchanged. The regression verifies the upstream error and the previous worktree report. |

Kody found two additional cases on the first PR head. Both reproduced before their patches.

| Finding | Disposition |
|---|---|
| Non-string versions skipped local protocol validation | The presence of the modern version key now triggers classification, including for null and numeric values. The transport test verifies forwarding and selection preservation. |
| Stalled reads could tie up the shared executor | Selected paths use bounded daemon threads with a two-second deadline. The regression verifies unreadable reports while a filesystem read remains blocked. |

The review follow-up passed all 2,930 tests, Ruff lint and format, dependency checks, and Pyright.

## Verification

- `uv run pytest -n auto`
- `uv run ruff check src tests`
- `uv run ruff format --check src tests`
- `uv run python tests/depcheck.py`
- `uv run pyright`
