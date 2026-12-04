---
title: "A lane session acts on its own lane with a shared worker token"
type: feature
ticket: '19'
created: '2026-12-03'
status: built
baseline_revision: 'a8713980431edeb71bde8b249233cbe119874031'
route: full
route_source: auto
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Lane sessions that read one tracked MCP config share one worker token, a worker holds only one lane, and so no lane session can act on its own lane.

**Approach:** The stdio proxy reports the git checkout the session works in, on every call. The daemon binds a shared worker's session to the one open lane of that worker its branch matches, and a worker may then hold many lanes with distinct branch keys. Approved by mgd43b: "Yes, file and build".

## Boundaries & Constraints

**Always:** One token per project and role (AD-8). Binding never grants: only open lanes owned by the authenticated worker are candidates, and the token's identity and role never change. Every lane-scoped worker command is scoped. No path reaches only the first of a worker's lanes: look the lane up by id and confirm it is active and the worker's. A refusal names the binding, never the token. A worker with exactly one active lane that is not declared shared behaves as today. `x-plotroom-cwd` keeps meaning the proxy's own directory (#349). No GitHub request is added.

**Never:** Present this as access control. Change `.github/workflows/ci.yml` or the pytest setup. Spawn `git` or any process per call.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Codex shape | proxy cwd is a linked worktree on lane A's branch | bound to A | none |
| Claude shape | proxy cwd is the main checkout, an ancestor's cwd (past `uv`) is the worktree | bound to A | none |
| Branch switch | detached at start, then the lane's branch, same proxy | refused, then bound | refusal says detached |
| Unbound | detached, default branch, main checkout only, no checkout, unreadable, no matching lane of this worker, two of its lanes match | reads work; writes, `pr_ci`, `ci_log`, `ack`, `ingest` refused | `forbidden` with the reason |
| Another worker's lane | the branch matches another worker's lane, alone or besides an own one | it is no candidate: only own lanes bind, nothing is granted | unbound if no own lane matches |
| Other lane | bound to A, targets B (`claim`, `release`, `lane_ready`, `lane_update`, `checklist_done`, `deploy_report`, `run_report`, `ingest`, `ack` of an item about B, `pr_ci`, `ci_log`) | refused, B unchanged | names branch and A |
| Colliding request_id | session B reuses A's id | no replay of A's receipt | `forbidden`, send a new id |
| Today | one active lane: no report, or a report and not shared | as before | as before |
| Older client, several lanes | no report, worker has two or more active lanes | read-only (`pr_ci`, `ci_log` and board reads work) | `forbidden`: read-only until it reports a binding |
| Overlap | `lane_start` for a worker with an intersecting branch or pattern | refused | `conflict` naming the lane |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/mcp/proxy.py` -- `_forward` adds headers behind the bearer and local-daemon gate
- `src/plotroom/adapters/mcp/checkout.py` (new) -- resolve the checkout; ancestor cwds on Linux and macOS
- `src/plotroom/core/lane_binding.py` (new) -- `SessionCheckout`, `SessionScope`, binding, key overlap
- `src/plotroom/core/lanes.py` -- `owns_lane`, `start_lane`, `infer_lane`
- `src/plotroom/core/roles.py` -- `OwnershipView` carries the scope
- `src/plotroom/core/ledger.py` -- `execute`, `read_pull_ci`, `read_job_log`: scope inside the same transaction
- `src/plotroom/core/worker_ci.py` -- ownership by bound lane
- `src/plotroom/core/{next_items,intake,work_items,clerk_import,trigger_actions}.py`, `app/runtime.py`, `adapters/store_sqlite` -- every one-lane-per-worker assumption; migration 0027 drops `uq_lanes_live_worker`
- `src/plotroom/app/{config,serve}.py`, `core/catalog.py` -- `workers.<name>.shared`

## Tasks & Acceptance

**Execution:**
- [x] `adapters/mcp/checkout.py`, `proxy.py` -- report checkout state, worktree root, branch, default branch per call
- [x] `core/lane_binding.py`, `roles.py`, `lanes.py`, `next_items.py`, `intake.py` -- bind and scope
- [x] `core/ledger.py`, `ports/store.py`, `store.py`, `worker_ci.py`, `adapters/mcp/server.py` -- carry the report to writes and CI reads
- [x] migration 0027, `lanes_sql.py`, callers of `worker_lane`, config -- many lanes per worker
- [x] `tests/test_lane_binding.py`, `tests/test_session_checkout.py`, `tests/test_lane_sessions.py` -- matrix and acceptance
- [x] `docs/running.md`, `docs/tools.md`, `README.md` -- binding, unbound cases, rollout, limit, Codex tool names

**Acceptance Criteria:**
- Given two sessions on different branches with one worker token, in both client shapes, when each claims, runs `lane_ready` and reads `pr_ci` and `ci_log`, then its own lane succeeds and the other lane and orchestrator-only tools are refused.

## Implementation Notes

- Checkpoint 1: approved by the building session on the go-ahead above (it was started by a coordinator to open the PR).
- Headers, sent only with a bearer to a local daemon: `x-plotroom-checkout` (`worktree`, `detached`, `main`, `none`, `unreadable`), `x-plotroom-worktree`, `x-plotroom-branch`, `x-plotroom-default-branch` (from `refs/remotes/origin/HEAD`), values percent-encoded.
- Parent cwd: only when the proxy's own cwd is a main checkout. The parent is the first ancestor that is not a `uv` or `uvx` launcher (by process name, a bounded walk). Its directory counts only if it is a linked worktree of the same git common directory; nothing further up is read, so a client started in the main checkout never takes the lane of whatever started it. A shell wrapper that does not `exec` leaves the session unbound. Linux reads `/proc/<pid>/{stat,cwd}`; macOS calls `proc_pidinfo` in libproc.
- Mid-session branch change: nothing is cached. The proxy rereads `.git` and `HEAD` for each request, and the daemon matches in the transaction that writes or reads.
- Which sessions are scoped: one that reports, when its worker is declared `shared = true` or holds two or more active lanes. One that reports nothing is read-only when its worker holds two or more, and as today otherwise. The daemon cannot otherwise tell a shared token from a per-lane one, and requirement 5 keeps per-lane tokens as today. Without the flag, a shared worker with a single active lane is unscoped.
- Candidates are the authenticated worker's own active lanes; two matches among them bind nothing; other workers' lanes are ignored.
- Claude Code CLI, measured 2026-12-03 (2.1.332, macOS, headless `-p`, a probe stdio server in a throwaway repository, isolated config directory, dead model endpoint): started inside a worktree (nested or sibling), the server's cwd is that worktree, direct or through `uv run`, and so is the parent `claude` process's; `claude --worktree <name>` from the main checkout starts it in `.claude/worktrees/<name>` on branch `worktree-<name>`; an entry added with `claude mcp add` in the main checkout behaves the same in a worktree session. So the CLI binds from the proxy's own cwd, like Codex. `CLAUDE_PROJECT_DIR` is set to the worktree too (unused). Not measured: the interactive terminal UI, the project `.mcp.json` approval flow, Linux.
- Default branch: the stored main-CI resource (`MAIN`, `attributes.branch`) and the proxy's report; with neither, `main` and `master`.

**The tightened ticket's four points, as built:**

1. *Binding never grants.* `session_scope` (`core/lane_binding.py`) takes candidates from `worker_lanes(<the authenticated worker>)` only; `Identity` and the role passed to every writer rule are unchanged; `owns_lane` still requires `lane.worker` to be the role's worker. Test: `test_another_workers_lane_is_never_a_candidate`.
2. *Every lane-scoped command is scoped.* Every command with a `worker` writer rule goes through `owns_lane`, `owns_run` or `owns_ack`; `ingest` goes through `Ledger.ingest`; `pr_ci` and `ci_log` through `worker_ci`. `test_every_command_a_worker_may_run_is_held_to_the_bound_lane_here` fails when a new worker command is added without a sibling test, and `test_a_bound_session_may_not_run_a_command_on_a_sibling_lane` shows each refused with the sibling unchanged. `owns_run` also refuses a run whose budget names another lane.
3. *No first-lane lookups.* `worker_lane` is gone from the port, unit of work, SQL and fakes. The budget-cap stop (`app/runtime.py`) and the pinned send (`adapters/switchboard.py`) use `holds_lane`: by id, active, the worker's. Idle refresh and clerk import ask for any lane; `infer_lane(worker=)` and the brief name a lane only when there is exactly one.
4. *Older clients.* `NO_REPORT`: with two or more active lanes, writes, `ack` and `ingest` are refused as read-only until the session reports a binding; reads stay. With one lane, as before.

## Plan Change Log

- 2026-12-03: the ticket was tightened after review (`origin/tree/lane-identity`, 6d7ee18) and relayed by the coordinator; the frozen block follows it. Amended: candidates are own lanes only (was: all lanes); every command that takes or implies a lane is scoped; lane lookups go by id; a session with no report is read-only when its worker has several lanes (was: as today). Added from the CLI measurement: the parent lookup skips only `uv`/`uvx` (was: any ancestor in the same checkout), which could bind a main-checkout client to its launcher's lane. KEEP: the rest of the design.

## Review Triage Log

Quick lens, one pass: medium 1, low 3, false 0, maybe-false 0. All four are patches, applied by the building session (each a direct correction; the implementer was not resumed for them).

| Finding | Verdict | Route | Evidence and action |
|---------|---------|-------|---------------------|
| A report the Desktop reader records on no lane makes the bound worker's own `ingest` of it fail for good | medium | patch | Confirmed in `record_claude`: `lane_id` None differed from the bound lane. A scoped worker now gets the recorded event back; test extended. |
| The `claude --worktree` advice to key a lane by `branch_pattern` does not reach `lane_ready` | low | patch | Confirmed: `ready_lane` and `checklist_import` look up the PR on `lane.branch`. Docs now say to key `branch` to the PR's branch and make a pattern cover it. |
| README's Codex worker block omits `deploy_report` and `ingest` | low | patch | Confirmed against `docs/running.md`; both added. |
| `claim_owners` has no caller | low | patch | Confirmed by search; deleted. |

Copilot review of the pull request, posted after it merged: medium 2, both confirmed, patched in a follow-up pull request.

| Finding | Verdict | Route | Evidence and action |
|---------|---------|-------|---------------------|
| 0027 drops the only index worker lanes are found by | medium | patch | Confirmed: no other index on `lanes`. Migration 0028 adds a partial index on `(worker, id)` for open lanes; a test reads the query plan. |
| An unassigned Desktop report cannot be reported once a sibling lane's archive leaves its worker unscoped | medium | patch | Confirmed in `_on_another_lane`. A report on no lane from the worker's own Desktop session is now replayed whatever the scope; tests archive the sibling and retry, as an older client and as an unflagged reporting one. |

## Design Notes

**Resolving the checkout (no subprocess).** Walk up from the resolved directory to the first `.git`. A directory is a main checkout. A file holds `gitdir: <path>`; that git dir is a linked worktree only if it has a `commondir` file (a submodule or `--separate-git-dir` checkout does not, and counts as main). `HEAD` of the git dir: `ref: refs/heads/<name>` is `worktree` with a branch; a hash is `detached`; `.invalid` (reftable) is `unreadable`. A missing directory is `unreadable` (a removed worktree must not resolve to the checkout above it). Read only regular files, bounded. `uv run` and `uvx` stay as the proxy's parent process and share its cwd: walk past ancestors whose process name is `uv` or `uvx` only (Linux `/proc/<pid>/comm`; macOS `pbi_comm`, 16 bytes at offset 48 of the same `proc_bsdinfo`), and take the first other ancestor as the parent. macOS libproc: `proc_pidinfo(pid, 3, 0, buf, 136)` gives the parent pid as a u32 at offset 16; `proc_pidinfo(pid, 9, 0, buf, 2352)` gives the cwd as a NUL-terminated path at offset 152, 1024 bytes; require the full size returned. Any failure ends the walk. Resolve off the event loop; a failure reports `unreadable` and never fails the forward. `StdioProxy` takes the ancestor source as an injectable argument.

**Server.** No `x-plotroom-checkout` header means no report (`None`; this includes a remote daemon, so there a worker with several lanes is read-only). A repeated, unknown or incomplete report (a `worktree` without a branch) is `unreadable`, never `None`. Decode with `errors="replace"`. `ProjectRequest` carries the report; the identity is unchanged.

**Scope.** One core function takes a reader (unit of work or read transaction), the role, the report or its absence, the shared set and the repository, and returns `None` (not scoped: today) or a `SessionScope` (bound lane id or none, plus the sentence a refusal uses). With no report and two or more active lanes it returns an unbound scope for writes only: its sentence says the session reports no working tree and is read-only until it reports a binding, and `pr_ci`/`ci_log` stay as today for it. It is evaluated inside the writer transaction, or the CI read transaction. `OwnershipView` carries it. `owns_lane` raises `LedgerError("forbidden", <reason>)` itself so the reason reaches the caller, and checks the target it is given, which on a retry is the recorded receipt's target. That is what stops a colliding `request_id` from replaying another lane's receipt; the refusal then also says to send a new `request_id`. `owns_ack` refuses a scoped unbound session, and for a bound one refuses an item about a sibling lane: find how each item kind that can be addressed to a worker names its lane, and treat items that name none as the worker's. Board reads (`snapshot`, `next`, `claims`, `wait`, and so on) are unchanged.

**Every lane-scoped command.** Enumerate the catalog's commands with a `worker` writer rule, plus `ingest` and any other worker write that takes or implies a lane. For each, a test shows that a sibling lane's target is refused and that lane is unchanged.

**Refusal reasons** name the branch and the bound lane, or why none bound: detached HEAD, main checkout only, not a git checkout, unreadable directory, default branch, no lane of this worker matches, two of its lanes match (name them), no report with several lanes. For `pr_ci`/`ci_log`, keep `WORKER_CI_REFUSAL` as the prefix and give the same text whether or not the PR or job exists. A bound session owns a PR only when its lane does (`owning_lane`, or the lane's own claims on an unmatched branch): another lane of the same worker does not count.

**Matching** uses `lane_matches_branch` over the authenticated worker's active lanes only.

**Key overlap at `lane_start`** is within one worker only (lanes of different workers on one branch are supported today). A lane's keys are its `branch` and, if set, its `branch_pattern`; refuse when any pair of keys of two lanes can match a common string. Decide pattern-against-pattern exactly, with `fnmatchcase`'s syntax (`*`, `?`, `[...]`, `[!...]`, an unclosed `[` is literal), so `sprint/a*` and `sprint/b*` are accepted and `sprint/*` against `sprint/a*` is refused. Keep the words "worker already has a lane" at the start of the message.

**One-lane assumptions** (no first-lane lookups; confirm each reached lane by id, active and the worker's). Replace `worker_lane` in the port, unit of work, SQL, and `tests/fakes.py` with a list of a worker's open lanes, then decide per caller: idle-worker refresh and clerk import ask whether it has any lane; `infer_lane(worker=)`, the trigger `send` lane and the brief's own-claims lane use it only when there is exactly one; the budget-cap stop in `app/runtime.py` must check the pinned lane itself (`find_lane`, its worker, not archived), or the stop for a second lane is silently dropped. Worker `ingest`: a scoped session records on its bound lane and is refused unbound; without a report, a worker with several lanes is refused with the same read-only sentence.

**Config.** `[projects.<id>.workers.<name>] shared = true` (a boolean; anything else is a config error). It also reaches the catalog.

**Tests.** Use real `git init` and `git worktree add` directories. The acceptance test runs real `plotroom connect --stdio` processes against an app served on loopback, with one `worker:agent` token: one session whose proxy cwd is its worktree, and one whose launcher process has the worktree as cwd while the proxy it spawns has the main checkout. Cover the measured Claude CLI shape (proxy and client both in the worktree, with and without a `uv` launcher), and a client in the main checkout started by a process in a lane worktree, which must stay unbound. Include detached HEAD followed by `git switch` with no proxy restart, and one lane worker with its own token in a plain checkout on a new proxy (unchanged). Reuse the harnesses in `tests/test_proxy_server.py`, `tests/test_token_binding.py`, `tests/rawproxy.py` and `tests/test_worker_ci.py`. CI is close to its time limit: keep the process-spawning tests few and fast. CI is Linux, so run the checkout tests locally to cover macOS.

**Docs.** `docs/running.md` (next to the #349 section): the binding, `shared`, the unbound cases, both client shapes and the measured CLI shape (a `claude --worktree` session is on `worktree-<name>` until it checks out its lane's branch; key the lane to the branch the session uses), older clients and remote daemons (read-only with several lanes), stay on the lane branch until post-merge steps are recorded, rollout (running proxies keep their version after a daemon upgrade: update client pins and restart sessions; restart the daemon, which migrates the ledger), limits (identifies sessions to stop mistakes, not access control against a same-user process; message delivery is per worker), and the tool names a lane session needs, with a `.codex/config.toml` example under `approval_policy = "never"`. `docs/tools.md`: replace "A worker has one lane at a time". `README.md`: the "One lane per worker" bullet, and add `pr_ci` and `ci_log` to the Codex approval block (`tests/test_docs_setup.py` checks README MCP blocks). Update the `lane_start`, `pr_ci` and `ci_log` tool docstrings where they are now wrong.

## Verification

**Commands:**
- `uv run --locked pytest -n 6 tests/test_lane_binding.py tests/test_session_checkout.py tests/test_lane_sessions.py` -- expected: pass
- `uv run --locked pytest -n 6 --dist worksteal` -- expected: pass
- `uv run --locked ruff check src tests && uv run --locked ruff format --check src tests && uv run --locked pyright` -- expected: clean

**Results, 2026-12-03, with `main` at #378 merged in:** 2819 passed (macOS, 3.14); ruff, pyright (3.14 and 3.15) and depcheck clean. The new and proxy tests also passed (258) from a detached main checkout with no global or system git config, on 3.14 and 3.15.

**Manual checks:**
- Claude Code desktop, live: this build session's stdio servers had the main checkout as cwd, some behind `uv`, and the parent `claude` process had the session's worktree, which is the shape the parent lookup reads.
- Linux, in local `python:3.14-slim` and `python:3.15-slim` containers with no network, git's files written by hand: a proxy in a worktree, and a client in a worktree starting it in the main checkout (also through a `uv`-named launcher), bound to the branch; a client in the main checkout started from the worktree stayed `main`.
