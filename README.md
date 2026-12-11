# Plotroom

**Run a team of coding agents on one repo without them stepping on each other.**

[![PyPI](https://img.shields.io/pypi/v/plotroom)](https://pypi.org/project/plotroom/)
[![Python 3.14](https://img.shields.io/badge/python-3.14-blue)](https://pypi.org/project/plotroom/)
[![CI](https://github.com/mgd43b/plotroom/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mgd43b/plotroom/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/pypi/l/plotroom)](LICENSE)

Plotroom is an MCP server that every Claude Code and Codex session on a project connects to. It
gives them one ledger: who owns which lane, which files each lane has claimed, what needs
attention next, whether a PR is safe to merge, and what still has to happen after it does. The
ledger lives outside every chat, so none of it is lost to compaction, a restart or a new session.

<p align="center">
  <img src="https://raw.githubusercontent.com/mgd43b/plotroom/main/docs/assets/hero.svg" width="100%" alt="Three coding sessions connect to one Plotroom ledger over MCP. Both workers claim tests/fixtures/user.json, and the orchestrator's next() call returns a claim_overlap item before either PR exists. The ledger also shows the lanes, a MERGE verdict for PR #12, the human's decision kept word for word, and a post-merge checklist that keeps the lane open.">
</p>

**[Quick start →](#quick-start)** Runs locally with no accounts, and GitHub reads are optional.

## The problem

Once two or three agents work on one repository at the same time, the trouble is rarely the
code. It's the coordination:

- **They collide.** Two sessions both edit `tests/fixtures/user.json`. You find out at merge
  time.
- **Handoffs vanish.** A session compacts or you open a new chat, and "tests is waiting on api
  for the fixture" is gone with the old context.
- **Promises get dropped.** "Verify CI after merge" was in the plan. The session that promised it
  ended, so nobody did it.
- **Your decisions get buried.** You settled something in one chat an hour ago. The agent that
  needs it is in another window and never saw it.
- **Merges are guesswork.** Is this PR's head the one that passed? Is main green right now? Did
  anyone read the review threads?

Plotroom gives every session the same answers, from one place.

## See it work

<p align="center">
  <img src="https://raw.githubusercontent.com/mgd43b/plotroom/main/docs/assets/demo.svg" width="100%" alt="Three session panes replay a run against a local Plotroom daemon. The orchestrator starts lanes api and tests. Both workers claim tests/fixtures/user.json, and the orchestrator's next() returns claim_overlap before either PR exists. The orchestrator records the decision 'api owns user.json; tests waits for it', the tests worker releases the file, and the overlap clears. The tests worker then waits on the orchestrator, whose wait wakes with lane_waiting. After the orchestrator's chat compacts, snapshot and decisions recover the lane and the exact words.">
</p>

Every call and result in the replay comes from a run against a local daemon, shortened to fit.
If you'd rather read than watch, [A session, call by call](docs/walkthrough.md) has the same run
as an abridged walkthrough, with its key results as JSON. The image also holds still when your
system asks for reduced motion.

## What you get

| Job | Tools | What it does for you |
|---|---|---|
| **Coordinate the work** | `lane_start`, `claim`, `next`, `wait`, `snapshot` | Gives each worker a lane, flags overlapping file claims before any PR exists, ranks what needs attention for each role, and lets a fresh chat pick up where the last one stopped. |
| **Merge safely** | `merge_gate`, `freeze`, `prs`, `ci_log`, `pr_ci` | Returns `MERGE` or `REFUSE` for the exact PR head, from its checks, review threads, main's CI, base freshness and overlaps. Lists every PR with who merged it, and reports a red main with its failing jobs. |
| **Keep promises** | `lane_ready`, `checklist_done`, `trigger` | Keeps a lane open after its PR merges until every post-merge step is recorded. Fires an action when a condition comes true, and tells a worker its PR merged. |
| **Keep your word** | `decide`, `ask`, `goal_set`, `goal` | Records your decisions word for word with where you said them, tracks questions tied to an issue comment and flags the stale ones, and checks goals like "every open issue in milestone 1 has an owner". |
| **And the rest** | `brief`, `search`, `budget_open`, `token_ref` | Drafts handoffs from the ticket, searches messages, decisions, asks, issue comments and PR bodies, tracks a run's spend against its cap and queues a stop request when it gets there, and reads the GitHub token from 1Password. |

Every token is bound to one project and one role: `orchestrator`, `clerk`, `worker:<name>`,
`drain` or `bridge`. Each call is checked against the caller's role, and anything not allowed is
refused with `forbidden`. The merge gate advises, and a person or a clerk session does the merge.
[The main tools, by job →](docs/tools.md)

## Quick start

You need macOS or Linux, [uv](https://docs.astral.sh/uv/) 0.13.8 or newer, and Python 3.14.
Plotroom needs SQLite 3.51.3 or newer, or the patched 3.44.6 or 3.50.7 backports.
The latest uv-managed Python 3.14 bundles a compatible SQLite; an older 3.14 patch release can
bundle an older one, so step 1 upgrades it first and `--managed-python` installs onto it.

**1. Install.**

```sh
uv python install 3.14 --upgrade
uv tool install --python 3.14 --managed-python plotroom
```

**2. Describe your project** in `~/.config/plotroom/config.toml`, the default location, with one
`workers` table per worker session:

```toml
[projects.myapp.workers.claude-1]
[projects.myapp.workers.codex-1]
```

**3. Start the daemon** and leave it running. It listens on `127.0.0.1:8765`.

```sh
plotroom serve
```

**4. Issue a token for each role.** Each command prints `{"token_id": "…", "token": "…"}` once,
and saves the bearer in `~/.config/plotroom/tokens.json` for local clients. That path is fixed, so
every client on this machine finds it, and `--no-local` skips the file. Clients only need the
`token_id`.

```sh
plotroom token issue --project myapp --role orchestrator
plotroom token issue --project myapp --role worker:claude-1
plotroom token issue --project myapp --role worker:codex-1
```

**5. Connect Claude Code.** Run this in each session's own working directory, such as its
worktree, with that session's `token_id`. The entry is saved for that directory only.

```sh
claude mcp add plotroom -- plotroom connect --stdio --existing-local --token-id ORCHESTRATOR_TOKEN_ID
```

**6. Connect Codex** in `~/.codex/config.toml`. Codex needs the approval mode, or it refuses every
call.

```toml
[mcp_servers.plotroom]
command = "plotroom"
args = ["connect", "--stdio", "--existing-local", "--token-id", "CODEX_1_TOKEN_ID"]
default_tools_approval_mode = "approve"
```

**7. Check it.** Ask each session to call `snapshot`. `data.project` should be `myapp`.

<details>
<summary><strong>More setup detail</strong>: ports, GitHub token, uvx, per-tool approval, a second Codex worker, lanes, the <code>connect</code> flags</summary>

- **Port.** To change it, set `port` at the top of the config. `port = 0` picks a free one, and
  local clients still find it. The ledger goes in `~/.local/share/plotroom`.
- **GitHub reads**, which `merge_gate`, `prs`, checklists and goals need, come from a token the
  daemon reads from `PLOTROOM_<PROJECT>_GITHUB_TOKEN` (for project `myapp`, `PLOTROOM_MYAPP_GITHUB_TOKEN`)
  or a `token_file`. A private repository needs a classic token (the `repo` scope) or a GitHub
  App. A fine-grained token cannot read a private repository's check runs, and `merge_gate` then
  answers `checks_unreadable`. A GitHub App needs read access to Actions, Checks, Commit
  statuses, Contents, Deployments, Issues and Pull requests. Add the repository to the project in
  `config.toml`:

  ```toml
  [projects.myapp.github]
  repository = "owner/repository"
  ```

  The first poll reads every pull request page, 100 per request, so a repository with 800 pull
  requests takes 8 requests and the poll lasts as long as they do. Every daemon start repeats that
  full pass once, so a restart refreshes every open pull request. `snapshot().github.backfill`
  shows the pass while it runs. More in
  [Features and configuration](docs/features.md#local-github-reads).
- **Main CI dispatch.** Set `wait_for_main_tip = true` in the project's GitHub table to wait for
  the configured workflow on the default branch's tip. `main_tip_grace_seconds` sets the dispatch
  wait and defaults to 90 seconds. The gate derives the main CI evidence window from
  `poll_seconds` and the measured polling cadence. See the
  [merge gate configuration](docs/features.md#local-merge-readiness).
- **Without installing.** Write `uvx --python 3.14 --managed-python plotroom` wherever the steps
  say `plotroom`, including in the client snippets. If uv already has an older Python 3.14,
  `uv python install 3.14 --upgrade` gets the latest patch release.
- **Codex approval, one tool at a time.** Instead of `default_tools_approval_mode`, give each tool
  its own table. Without either, `codex exec` refuses every call with `MCP tool call requires
  approval, but approval policy is never`. This is a complete worker configuration, with the
  tools a worker uses:

  ```toml
  [mcp_servers.plotroom]
  command = "plotroom"
  args = ["connect", "--stdio", "--existing-local", "--token-id", "CODEX_1_TOKEN_ID"]

  [mcp_servers.plotroom.tools.snapshot]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.next]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.wait]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.ack]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.claim]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.release]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.claims]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.overlaps]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.lane_update]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.lane_ready]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.checklist_done]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.run_report]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.deploy_report]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.ingest]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.pr_ci]
  approval_mode = "approve"
  [mcp_servers.plotroom.tools.ci_log]
  approval_mode = "approve"
  ```

- **A second Codex worker** with its own token: override the arguments when you launch it,
  `codex -c 'mcp_servers.plotroom.args=["connect", "--stdio", "--existing-local", "--token-id", "TOKEN_ID"]'`.
- **One directory per Claude session.** A second Claude session started in the same directory
  would connect with the first one's role.
- **One lane per worker, or several told apart by branch.** The orchestrator starts a lane for a
  worker with `lane_start`. A worker may hold more than one only when no branch could match two of
  them (otherwise the start is refused with `worker already has a lane`). Lane sessions that share
  one worker token are then bound to a lane by the git worktree and branch they work in
  ([share one worker token](docs/running.md#share-one-worker-token-between-lane-sessions)).
  `lane_ready` is refused unless the lane's PR is open at exactly that head, as Plotroom's GitHub
  projection shows it or a fresh read of GitHub confirms in the same call; a refusal says what the
  projection holds. A lane whose PR merged stays open
  until its post-merge steps are recorded, and `lane_archive` then ends it.
- **Every role sees every tool.** Each call is checked against the caller's role, and anything
  not allowed is refused with `forbidden`.
- **`--existing-local`** connects only to a daemon that is already running on this machine, with a
  token stored locally. It never starts one, so start `plotroom serve` first. Without the flag,
  `connect` starts a daemon on demand. `plotroom connect --help` and `plotroom watch --help`
  list it.
- **`--token-id`** picks the client's token. You can leave it out only when this data directory
  has a single local token.
- If your client can't find `plotroom`, use the absolute path that `command -v plotroom` prints.

</details>

<details>
<summary><strong>Try it without credentials</strong>: seven tests play the orchestrator and its workers</summary>

The test suite plays an orchestrator and its workers against temporary local daemons. You need
no agents, credentials or live repository.

```sh
git clone https://github.com/mgd43b/plotroom.git
cd plotroom
uv sync --locked --python 3.14
uv run --locked --python 3.14 python -m pytest -v \
  tests/test_lanes.py::test_local_lane_smoke \
  tests/test_claims_e2e.py::test_conflicting_claim_reported_when_made \
  tests/test_epic6_e2e.py
```

You should see **7 passed**. [The lane smoke test](tests/test_lanes.py) has a worker mark its lane
as waiting and the orchestrator recover that state after a daemon restart.
[The claims test](tests/test_claims_e2e.py) opens an overlap and clears it as the workers change
scope. [The brief and checklist tests](tests/test_epic6_e2e.py) draft a handoff that lists other
lanes' claims, and keep a merged lane open until its post-merge check is recorded.

</details>

<details>
<summary><strong>Other ways to run it</strong>: a checkout, Docker, Helm, a Switchboard relay, <code>plotroom watch</code></summary>

- **From a checkout**, to run the code on `main`: see [Running Plotroom](docs/running.md#run-your-own-local-instance).
- **Hosted**, as a container or on Kubernetes. Hosted instances serve MCP over HTTP with a
  project-scoped bearer. See [Running Plotroom](docs/running.md) for Docker Compose and the Helm
  chart on kind.

  ```sh
  docker pull ghcr.io/mgd43b/plotroom:0.1.2
  helm pull oci://ghcr.io/mgd43b/charts/plotroom --version 0.1.1
  ```

  The latest Helm chart is 0.1.1, and it pins the 0.1.1 image.

- **Woken by GitHub webhooks**, optionally: give a project a signing secret
  (`PLOTROOM_MYAPP_GITHUB_WEBHOOK_SECRET`, `webhook_secret_file` or `webhook_secret_ref`) and point
  a repository webhook or a GitHub App's webhook, sending `application/json`, at
  `https://your-host/webhooks/github` through a tunnel or an ingress that terminates TLS, with that
  host in `allowed_hosts`. A signed delivery wakes the poller to read the change from GitHub before
  the next interval; interval polling goes on regardless. Events, App permissions and limits are in
  [Features](docs/features.md#wake-polling-from-github-webhooks), and exposing the path in
  [Running Plotroom](docs/running.md#receive-github-webhooks).
- **Over a Switchboard relay**, for workers that talk through one: `plotroom bridge`. See
  [Running Plotroom](docs/running.md#verify-the-switchboard-bridge-locally).
- **`plotroom watch --existing-local --token-id TOKEN_ID`** waits for the next board change you can
  see and prints it. It's a way for a session to sleep until there is something to do.
- **`plotroom gate PR --head SHA --token-id TOKEN_ID`** reads the merge gate's verdict for that
  head once, prints it as JSON and exits 0 for `MERGE`, 3 for `REFUSE` and 1 when the call fails,
  for a merge script that wants the gate's advice ([what Plotroom does](docs/tools.md)).
- **`watcher_not_running`** is an item for the orchestrator when nobody is waiting (`wait`, or
  `plotroom watch`, which calls it) for a role the project expects to be watched. By default
  those roles are `orchestrator` and `clerk`. `watch` exits after it prints a change, so run it in
  a loop to keep the item cleared. The item clears on the next tick after the wait begins. To
  change which roles must be watched, set `watchers` in the project's table, such as
  `watchers = ["orchestrator"]`, or `watchers = []` for none.

  ```toml
  [projects.myapp]
  watchers = ["orchestrator"]
  ```

  ```sh
  while true; do plotroom watch --existing-local --token-id ORCHESTRATOR_TOKEN_ID || sleep 5; done
  ```

</details>

## Status

Plotroom is young and usable today. Version 0.1.2 is a [GitHub release], a [PyPI package] and a
[GHCR image] with native `linux/amd64` and `linux/arm64` variants. The public
[Helm OCI chart](https://github.com/users/mgd43b/packages/container/charts%2Fplotroom/1666409399)
is still at 0.1.1 and pins the 0.1.1 image.

- **Works in 0.1.2:** lanes, claims and overlaps, `next` and `wait`, `merge_gate`, post-merge
  checklists, triggers, decisions, asks and goals, briefs, search and spend caps.
- **New in 0.1.2:** `prs` and merge records, red-main reports with `ci_log`, lane merge notices,
  and the 1Password `token_ref`. The live check of `token_ref` with 1Password is still open
  ([#274](https://github.com/mgd43b/plotroom/issues/274)).
- **Not done yet:** Plotroom's own merges and branch updates run only against test fixtures, and
  a live `MERGE` verdict on a private repository is still to come. The details are below.

<details>
<summary><strong>What's verified, and what's still open</strong></summary>

**Verified so far:**
- The GitHub poller was exercised against a dedicated live test repository
  ([#29](https://github.com/mgd43b/plotroom/issues/29)).
- A local daemon refreshed a GitHub App installation token using a mounted key
  ([#39](https://github.com/mgd43b/plotroom/issues/39)).
- The local daemon, an isolated Docker Compose run and the available integrated CI checks passed
  ([#46](https://github.com/mgd43b/plotroom/issues/46)).
- CI exercises the Helm chart on disposable kind clusters, where Claude Code and Codex
  connections have also been verified ([#123](https://github.com/mgd43b/plotroom/issues/123)).

**Not done yet:**
- The merge gate advises, and a person or a clerk session merges. Plotroom's own merges and
  branch updates run only against injected test fixtures. Stale CI and the automatic branch
  update are [#67](https://github.com/mgd43b/plotroom/issues/67).
- A live `MERGE` verdict on a private repository is
  [#278](https://github.com/mgd43b/plotroom/issues/278).
- Hosted GitHub App refresh, hosted Switchboard bridge delivery and live deployment evidence are
  in [Epic #2](https://github.com/mgd43b/plotroom/issues/2).
- Running this repository's own clerk on Plotroom's tools is
  [#110](https://github.com/mgd43b/plotroom/issues/110), and the live pilot for coordinating
  Plotroom's own development is deferred.
- Fuller setup and client documentation from the 0.1.1 trial is
  [#283](https://github.com/mgd43b/plotroom/issues/283).

</details>

[GitHub release]: https://github.com/mgd43b/plotroom/releases/tag/v0.1.2
[PyPI package]: https://pypi.org/project/plotroom/0.1.2/
[GHCR image]: https://github.com/users/mgd43b/packages/container/plotroom/1673301697

<a id="track-openrouter-spend"></a>

## Documentation

| Doc | What's in it |
|---|---|
| [What Plotroom does](docs/tools.md) | The main tools, grouped by job |
| [A session, call by call](docs/walkthrough.md) | The demo's run as text, abridged, with its key results as JSON |
| [Running Plotroom](docs/running.md) | From a checkout, Docker Compose, the Helm chart on kind, backups, the Switchboard bridge |
| [Features and configuration](docs/features.md) | GitHub reads, the merge gate, Kodus review, briefs, checklists, operator goals, search |
| [Lane merge notices](docs/lane-merge-notices.md) | Telling a worker its PR merged, and the routes to reach it |
| [Secret-manager references](docs/secret-manager-reference.md) | Naming the GitHub token by a 1Password reference |
| [OpenRouter spend](docs/openrouter-spend.md) | Metering a run's spend against its cap |
| [Releasing and publishing](docs/releasing.md) | Maintainers: releasing to PyPI and GHCR, and publishing the Helm chart |
| [Auto-merge and the Merge gate](docs/auto-merge.md) | How this repository's own PRs reach `main` |
| [Contributing](CONTRIBUTING.md) | The checks CI runs, the parallel test run, and finding slow and hung tests |

## How it's built

One daemon owns a data directory and holds a lock on it. Each project is its own SQLite file,
holding an append-only event log. Commands are checked against the writer-rule table, and every
retried call is idempotent. GitHub is read by polling, so no public webhook endpoint is needed. The
same build runs on a laptop over stdio and hosted in Docker or Kubernetes, with several projects
per instance.

- [Architecture](_bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md)
- [The plan: initiative and epics](_bmad-output/initiative-orchestration-control-plane/initiative-orchestration-control-plane.md)
- [How this repository coordinates its own development](coordination/README.md)

## License

[MIT](LICENSE)
