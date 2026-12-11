# Running Plotroom

How to run Plotroom from a checkout: as a local daemon, with Docker Compose, on a local kind cluster with the Helm chart, and with the Switchboard bridge. Back to the [README](../README.md).

## Run your own local instance

Plotroom runs from source as a local daemon with a SQLite ledger per project.
Save this one-worker example as `plotroom.toml` next to the checkout. The
relative `data_dir` keeps the ledger alongside the config, outside the
checkout.

```toml
data_dir = "plotroom-data"

[projects.example.workers.agent]
```

From the checkout, run `uv run --locked plotroom serve --config ../plotroom.toml` in one
terminal. In a second terminal, from the same checkout, issue a project-scoped token for each role.

```sh
uv run --locked plotroom token issue --config ../plotroom.toml --project example --role orchestrator
uv run --locked plotroom token issue --config ../plotroom.toml --project example --role worker:agent
```

Configure each MCP client to launch the stdio proxy. Set `--project` to the absolute checkout
path so uv finds the project even when the client starts elsewhere. Set `--config` to the absolute
TOML path and replace `YOUR_TOKEN_ID` with the ID for that client's role.

```sh
uv --project /path/to/plotroom run --locked plotroom connect --stdio \
  --config /path/to/plotroom.toml --token-id YOUR_TOKEN_ID
```

Call `snapshot()` in each connected MCP client. The response should show
`data.project` as `example`. The token commands generate the credentials locally. Use
the returned `token_id` in the client command and keep the bearer `token` private.

The checkout runs the code on `main`, which can be ahead of the latest release. To install the
release instead, follow the [quick start in the README](../README.md#quick-start).

On macOS and Linux, `plotroom connect --stdio` with a config-derived URL uses a private Unix socket
to verify the local daemon before sending credentials or MCP requests. Restart any `plotroom serve`
process that was already running before upgrading so it can publish this socket. Explicit URLs
continue to use HTTP or HTTPS as configured.

For an explicit HTTPS URL with a bearer token, Plotroom verifies the certificate chain and hostname.
Set `SSL_CERT_FILE` to a PEM CA bundle or `SSL_CERT_DIR` to an OpenSSL hashed CA directory to
configure trust. These bearer connections go directly to the endpoint and bypass environment proxies.

Docker Compose and the Helm chart are covered below. See the [local server and ledger design](../_bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/epic-server-and-ledger.md)
and the [architecture notes](../_bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md).

### Give a session read-only access

Issue a separate project-scoped token and pass its ID to the observer's MCP client:

~~~sh
plotroom token issue --config plotroom.toml --project example --role observer
~~~

An observer can read the same committed board, lanes, items, search results, and CI evidence
as the orchestrator. It can also wait for board changes. Observer calls cannot acknowledge or
write, claim work, or send messages. A merge-gate read uses the stored evidence, so SHA-pinned
live confirmation is refused. `brief` can read a live ticket source and is reserved for the
orchestrator. Issuing an observer token leaves item routing and watcher requirements in place.

### Limit a token to one directory

Claude Code applies a repository's local MCP entry in every worktree of that repository, so an
orchestrator entry, and its token, is visible to every lane session on the machine. A token can
carry a binding: a working-directory prefix. The stdio proxy reports the directory it runs in, and
the server refuses each call from a bound token whose reported directory is outside the binding.
It also refuses a bound token that reports no directory, such as a direct HTTP caller. The error
names the binding and never the token. Tokens without a binding behave as before, and a token file
from before bindings works unchanged.

```sh
plotroom token issue --config plotroom.toml --project example --role orchestrator \
  --bind-dir /path/to/the/orchestrator/checkout
plotroom token bind --config plotroom.toml TOKEN_ID /path/to/the/orchestrator/checkout
plotroom token show --config plotroom.toml            # every token; add a token ID for one
plotroom token unbind --config plotroom.toml TOKEN_ID
```

These commands work without a running daemon, and a change applies to the next request. A binding
is stored with symlinks resolved, and a reported directory is resolved the same way, so a symlink
cannot move a path in or out. Paths compare by whole components: a binding of `/a/b` admits
`/a/b/c` and not `/a/bc`. The directory is the proxy's own working directory, so launch it with
`uv --project /path/to/plotroom run ...` rather than `uv --directory`, which changes the
directory the proxy sees to the checkout. The server does the resolving, so a binding assumes the
server and the proxy share a filesystem: use it with a local daemon. The proxy reports its
directory only to a local daemon (the private socket or a loopback URL), never to a remote
endpoint, so a bound token used through one is refused. A binding admits every directory under it,
including a lane worktree nested inside the bound checkout (Claude Code's default puts worktrees
under `.claude/worktrees/`). Bind the orchestrator token to a directory that contains no lane
worktree, or keep lane worktrees outside the bound tree, after symlinks are resolved. (Binding a
session id instead of a directory is not supported yet.)

**This guards against mistakes, not against a lane determined to use the token.** The client reports
its own directory, so a caller can report any directory. Every lane runs as the same operating
system user, which can read the local token file and so can use any token in it. A binding stops a
lane from calling the orchestrator's tools by accident, such as through an inherited MCP entry. It
is not an access control.

### Share one worker token between lane sessions

Lane sessions that read one tracked MCP config, such as a checked-in `.codex/config.toml`, all
connect with one worker token. The stdio proxy reports the git checkout each session works in, on
every call, and the daemon binds the session to the one open lane of that worker whose branch it
matches: the lane's `branch_pattern` when it has one, else its `branch`. A worker may hold many
lanes at once, as long as no branch could match the keys of two of them; `lane_start` refuses a lane
that could, naming the lane it meets. Declare such a worker:

```toml
[projects.myapp.workers.agent]
shared = true
```

A session that reports its checkout is **scoped** when its worker is declared `shared` or holds two
or more open lanes. The daemon cannot otherwise tell a shared token from a lane's own, so declare
the worker: without the flag, a shared worker with a single open lane is not scoped. A worker with
exactly one open lane and no flag, such as a token per lane, works as it did before.

A scoped session bound to a lane acts on that lane only: `claim`, `release`, `lane_update`,
`lane_ready`, `checklist_done`, `deploy_report`, `run_report` and `ingest` are refused for another
lane (`run_report` also for a run whose budget names another lane), `pr_ci` and `ci_log` read only that lane's pull requests, and `ack` is refused for an item
about another open lane of the worker (an item that names none may be acknowledged by any of them).
The binding never grants anything: only the authenticated worker's own lanes are candidates, and
the token's role stays what it is. Board reads such as `snapshot`, `next`, `claims` and `wait` are
unchanged and show all of the worker's lanes. Sessions of one worker share its `request_id`s, so
use unique ones: reusing another lane's is refused rather than answered with its result.

**Where the checkout comes from.** A session is bound only through a linked worktree
(`git worktree add`) on a branch:

- When the proxy's own working directory is in a linked worktree, that worktree counts. Codex
  CLI sessions started with `codex exec -C <worktree>` and Claude Code CLI sessions started
  in the worktree launch the proxy there.
- When the proxy starts in the repository's main checkout, for a client that does that while it
  works in a worktree, the parent process's working directory counts if it is a linked worktree of
  the same repository. `uv` and `uvx` launchers are not counted as the parent, and nothing above
  the parent is read, so a client started in the main checkout never takes the lane of whatever
  started it. A shell wrapper that does not `exec` the proxy leaves the session unbound. This
  lookup reads `/proc` on Linux and asks libproc on macOS.

**Codex Desktop threads.** Desktop can start the stdio proxy in the app's own per-thread
worktree on a detached `HEAD`, even when the thread runs commands in an existing lane
worktree. In that thread, call `session_worktree` with
`{"directory": "/absolute/path/to/lane-worktree"}` before the first lane write. The selection
belongs to that proxy, so repeat it after restarting the session. The proxy checks the selected
directory against its own checkout's Git repository. If the proxy starts outside that repository,
add `--repository-root /absolute/path/to/repository-checkout` to its `plotroom connect --stdio`
arguments. The daemon applies the usual lane checks using the selected worktree's current
branch. A selection replaces the previous path even if the new directory is missing or belongs
to another repository, in which case the daemon refuses scoped writes. A directory-bound token
still uses the proxy's actual working directory.

With a 0.4.0 or 0.4.1 proxy, start a second stdio proxy by hand from the lane worktree and use its
stdin and stdout for the thread's MCP calls. For example, launch this command with the thread's
MCP client:

```sh
cd /absolute/path/to/lane-worktree && exec plotroom connect --stdio --existing-local \
  --config /absolute/path/to/plotroom.toml \
  --token-id AGENT_TOKEN_ID
```

The Claude Code CLI was measured on 2026-12-03 (version 2.1.332, macOS, headless `-p`): started
inside a worktree, it starts the server in that worktree, directly or through `uv run`; an entry
added with `claude mcp add` in the main checkout behaves the same in a worktree session. The
interactive terminal UI, the project `.mcp.json` approval flow and Linux were not measured.
`claude --worktree <name>` starts the session in `.claude/worktrees/<name>` on the branch
`worktree-<name>`, and it stays on that branch until it checks out another.

**Key each lane to the branch its pull request comes from.** `lane_ready` accepts a pull request
on the lane's `branch`, so name the branch the session works on there. When the lane also has a
`branch_pattern`, the pattern alone binds sessions, so make it cover `branch` too, and `lane_ready`
also accepts a pull request on any other branch the pattern matches. A successful `lane_ready`
clears the pattern and keeps only the PR's exact branch, including after the merge. The worker
can then start a sibling lane on another branch the old pattern matched. If the branch changed,
Plotroom records a `core.lane_branch_changed` event, and polls and merges follow the new branch.
When a live merge has one clear lane owner, it can bind that lane even before `lane_ready`.
Before then, a pull request on a branch only one lane's pattern matches already belongs to that
lane: its events name the lane, and it raises no overlap with the lane's own claims.
Merges first seen in the initial history scan stay historical.
Before reporting ready, the orchestrator can set a branch that the pattern matches with
`lane_branch(lane, branch)`. Moving to a branch already held by another open lane is refused.
A refused `lane_ready` names the branch it found and the lane's branch and pattern it compared.

**When a session is bound to no lane**, board reads work, and writes, `ack`, `ingest`, `pr_ci` and
`ci_log` are refused with the reason:

- the worktree has a detached `HEAD`, as it does during a rebase;
- it is on the default branch (the one GitHub names for the configured repository or
  `refs/remotes/origin/HEAD` does; with neither, `main` and `master`);
- the session works only in a main checkout, or in no git checkout;
- the directory or git's files there cannot be read, as for a removed worktree or a repository that
  keeps its refs in `reftable`;
- no lane of the worker matches the branch, or two of its lanes do.

Nothing is cached: after a branch switch the next call is judged by the new branch. Keep the session
on its lane's branch until the post-merge steps are recorded with `checklist_done`.

**Older clients and remote daemons.** A proxy from before 0.4.0, a direct HTTP caller and a
proxy talking to a remote endpoint report no checkout (a remote daemon is told nothing about the
filesystem, so it cannot bind). While their worker holds two or more open lanes, clients that report
no checkout are **read-only**: board reads, `pr_ci` and `ci_log` work as before, for all of the
worker's lanes, and every write is refused. With one open lane they work as before.

**Rollout.** To pick up `session_worktree`, update the proxy binary or version pin and restart
the Desktop session. When upgrading from before 0.4.0, restart `plotroom serve`. It saves a backup
and migrates the ledger on startup. An older daemon cannot open the migrated ledger. Declare shared
workers before starting their lanes.

**Limits.** As with a directory binding, the client reports its own checkout: this tells sessions
apart to stop mistakes and is not access control against a process of the same user. Under a shared
worker, a session that names a sibling lane's worktree binds to that lane. Delivery is
per worker, not per lane: merge notices, trigger messages and a budget `stop` go to the worker's one
channel. While a worker holds several lanes, reports read from its Claude Desktop session are
recorded on no lane, a trigger that sends to it is tied to none, and its lane briefs list all of its
claims with the other lanes' claims.

**The tools a lane session needs** are `snapshot`, `next`, `wait`, `ack`, `claim`, `release`,
`claims`, `overlaps`, `lane_update`, `lane_ready`, `checklist_done`, `deploy_report`, `run_report`,
`ingest`, `pr_ci` and `ci_log`. Include `session_worktree` for Desktop threads that need to select
a worktree. With `approval_policy = "never"` and a write-limited sandbox managed by Codex,
approve the tools in advance, for example in the repository's `.codex/config.toml`:

```toml
approval_policy = "never"

[mcp_servers.plotroom]
command = "plotroom"
args = ["connect", "--stdio", "--existing-local", "--token-id", "AGENT_TOKEN_ID"]

[mcp_servers.plotroom.tools.session_worktree]
approval_mode = "approve"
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
[mcp_servers.plotroom.tools.deploy_report]
approval_mode = "approve"
[mcp_servers.plotroom.tools.run_report]
approval_mode = "approve"
[mcp_servers.plotroom.tools.ingest]
approval_mode = "approve"
[mcp_servers.plotroom.tools.pr_ci]
approval_mode = "approve"
[mcp_servers.plotroom.tools.ci_log]
approval_mode = "approve"
```

For `session_worktree`, `approval_mode = "prompt"` controls approval of the whole call, including
when it names a sibling lane's worktree. By design, with `approval_policy = "never"`, Codex runs
the call without asking with full write access or an externally managed sandbox. It refuses the call
in a write-limited sandbox managed by Codex. With an interactive approval policy, Codex requests
approval.

## Keep GitHub's rate limit for your other tools

A personal access token's REST limit is 5,000 requests an hour, **shared by every token and OAuth
app of the same GitHub user**: the `gh` CLI, other tools, and any CI job that runs with that user's
token. A poller that spent the whole hour would starve all of them (a release job that fails on
`API rate limit exceeded` is the usual sign). So Plotroom keeps a floor under the limit. It reads
the `X-RateLimit-*` headers of every response and, per project:

- **Spend is logged.** Each poll cycle logs `GitHub poll cycle made N requests; last
  X-RateLimit-Remaining seen: R of L`. Use it to tune `poll_seconds`: a cycle's cost is mostly the
  detail reads, so a longer interval is the way to spend less. Reads that do not follow
  `poll_seconds` are counted apart, by caller, as `on demand since the last cycle: confirm_gate 12,
  read_pull_head 3, ticket_tree 2`: a merge-gate confirm, a `lane_ready` or `checklist_done` pull request read and the
  ticket tree (`read_head_merge` checks whether a pending checklist's new head only merges the
  default branch). A large on-demand count means changing a caller, not the interval.
- **Under twice the floor, optional reads wait.** Deployments, Kodus reviews of pull requests
  without an open merge verdict, merge-commit backfill and kept job logs stop. Everything the merge
  gate reads continues.
- **Under the floor, polling holds until the limit resets.** One warning says so and gives the
  reset time. The hold is saved, so a restart does not spend what the hold is keeping (and `rate_floor = 0`
frees a saved hold). The floor is checked
between reads of a cycle, not inside one, so a cycle that crosses it can finish, spending up to
one cycle's reads below it. While a
  pull request has an open merge verdict, only the reads that keep its evidence fresh go on, at
  the normal interval, and they stop when a quarter of the floor is left. Without an open verdict
  nothing is read until the reset.
- **A start-up obeys the floor too.** The first pass after a start from a cold or stale store
  reads every open pull request (the list, then each one's files, text, checks and threads). It
  checks the floor between list pages and between pull requests, stops when it is crossed, and
  after the reset starts again; pull requests it did not reach are read first.
- **On-demand callers below the floor.** The floor applies to them as well, with one exception:
  the reads a merge needs. Below the floor, `merge_gate` with a pinned head still confirms
  against GitHub, and so do the ticket tree's briefs, until a quarter of the floor is left; below
  that the gate fails closed (the refusal says GitHub is unavailable) and a brief is refused.
  `lane_ready` on a head the projection lacks is refused without a read, and a pending checklist
  whose head moves is dropped with its item. Nothing else reads below the floor.
- **Stale, not wrong.** The board's `github` summary carries `age_seconds` (how old the last
  reading is), and, while held, a `holding` note with the reset time. It does not report GitHub as
  unavailable. The merge gate still refuses evidence older than its window, as it does when polling
  stops for any reason, so a held project does not merge on old facts.

The floor defaults to 20% of the limit GitHub reports (1,000 of 5,000). Set it per project, as a
request count or a share; `0` turns it off:

```toml
[projects.example.github]
repository = "owner/repository"
rate_floor = "30%"   # or a count, such as rate_floor = 1500
```

A floor above the limit holds polling for good, so keep it well under. A GitHub App installation
has its own limit, separate from your user's (5,000 an hour to start, higher for a larger
installation), so a project that uses one (see [GitHub App credentials](features.md#github-app-credentials)) leaves the user's budget to
the user's other tools. The floor applies to an App's limit as well, as a share of it.
GraphQL reads (review threads and merge records) count in a separate bucket that the floor does not
watch.

## Configure the main CI dispatch wait

In a project's `[projects.example.github]` table, `main_tip_grace_seconds` defaults to 90
and applies to dispatch when `wait_for_main_tip = true`. The gate's main CI evidence
window starts at twice `poll_seconds` and can widen with the measured cadence.
Keep `main_tip_grace_seconds` at least as long as the repository's observed dispatch lag.
With the default 90-second wait, a slow dispatch (3 of 77 main commits in a trial on a
private consumer repository) can let a PR merge before main's run exists. See
[merge readiness](features.md#local-merge-readiness).

## When a GitHub read keeps failing

A read that fails without being refused or rate limited (an HTTP error such as a 503, a timeout, or
a reply that cannot be parsed) marks what it reads as incomplete, and `merge_gate` refuses whatever
depends on it until a read succeeds.

- **The log says why.** `GitHub projection refresh failed: resource main_runs, scope -, error
  GitHubServerError, HTTP 503, endpoint /repos/owner/repository/actions/runs, failing since T`. It
  names the error class, and for an HTTP error the status and URL path (a timeout or connection
  error has the path, a reply that cannot be parsed has none). Any error that is not an HTTP error
  also names the file and line in Plotroom where it was raised, and a message of Plotroom's own when
  it has one: `error GitHubPagesShifted (GitHub pages shifted during the read), raised at ci.py:N`
  when a check run was created while a head's runs were being paged. It never quotes the
  reply, the text of a parse error, or the query string. The first failure is logged, then one
  line every 10 minutes while it lasts.
- **The stored state keeps the streak:** when it began, when the read last failed, and the cause the
  log names. From the second failing cycle, `merge_gate` names a failing read of the head's check
  runs (`checks_unreadable`) or of the PR's comparison (`overlap_unreadable`) and when it began.
- **A failing read of the default branch is on the board.** `main_runs` (the branch's workflow runs
  and tip) and `main_ci` (the runs of `ci_workflow`) are judged apart. From the second failing
  cycle, `snapshot().github.failing` lists the read with `since` and a reason (ahead of lanes and
  items; a very tight token budget drops the reason), until about fifteen minutes after the last
  failure. `merge_gate` names it too. A `main_runs` failure refuses with `overlap_unreadable`,
  since no open pull request gets a new comparison with the default branch without that read. A
  `main_ci` failure refuses with `main_no_verdict`, which comes first and also names a failing
  `main_runs`, as a `main_red` refusal does.
- **It ends by itself.** A successful read clears the record. A refusal (HTTP 401 or 403) replaces
  it and is reported as a [refusal](features.md#local-github-reads). A rate limit leaves it as it
  was.

## Receive GitHub webhooks

A signed GitHub delivery can wake a project's poller between intervals; the setup and what each
event reads are under [wake polling from GitHub webhooks](features.md#wake-polling-from-github-webhooks).
Interval polling keeps running either way, so keep `poll_seconds` at a value you can live with if
deliveries stop: GitHub retries nothing on its own, and a delivery that never arrives is covered
only by the next interval.

GitHub has to reach `POST /webhooks/github` over HTTPS. Plotroom serves plain HTTP and checks the
`Host` header of every request, the webhook path included, so put one of these in front of it:

- **A tunnel** to the daemon's local port, such as Cloudflare Tunnel or ngrok. It terminates TLS.
  Route only the path `/webhooks/github` to Plotroom if the tunnel can; the tool surface and
  `/backup` need a bearer, and a delivery's signature does not authenticate them.
- **An ingress or reverse proxy** that terminates TLS and forwards the exact path to the daemon.
  The Helm chart can render one (below).

Either way, add the public host name to `allowed_hosts`, exactly as the proxy forwards it in
`Host` (with no port for HTTPS on 443), or every delivery gets 421. Keep the built-in local entries:

```toml
allowed_hosts = ["localhost:*", "127.0.0.1:*", "[::1]:*", "hooks.example.org"]
```

The variable `PLOTROOM_ALLOWED_HOSTS` sets the same list. To check the route, create the webhook
and watch for its `ping` in the log (`GitHub webhook delivery ping`); GitHub's Recent Deliveries
page can redeliver any delivery. A redelivery within 24 hours of the first is answered 202 and
starts no second poll.

## Run locally with Docker Compose

From the checkout, choose a Compose project name for this instance. Compose
builds the image and mounts a named volume at `/data` for the project databases
and the hashed instance token registry. The HTTP port is published on loopback.

```sh
export PLOTROOM_PROJECTS=compose-demo
docker compose -p plotroom-local up --build --detach --wait
curl --fail http://127.0.0.1:8765/healthz
curl --fail http://127.0.0.1:8765/readyz/compose-demo
docker compose -p plotroom-local run --rm --no-deps -T plotroom \
  token issue --no-local --project compose-demo --role orchestrator
```

Store the returned token privately. Configure an MCP HTTP client with
`http://127.0.0.1:8765/mcp` and send the token as a bearer. Call `snapshot` to
check the project. In a disposable instance, call `decide` with these arguments.

```json
{
  "who": "Fixture operator",
  "exact_words": "Compose restart fixture",
  "where_ref": {"kind": "chat", "ref": "compose-fixture"},
  "governs": [],
  "settles": [],
  "request_id": "compose-fixture-one"
}
```

Restart the service, then use the same bearer to call `snapshot` and `decisions`.
The project and decision should still be present. The event is stored in the volume.

```sh
docker compose -p plotroom-local restart plotroom
docker compose -p plotroom-local up --detach --wait --no-build
curl --fail http://127.0.0.1:8765/readyz/compose-demo
```

Keep the project name and configuration consistent between commands. Set
`PLOTROOM_HTTP_PORT` before the first `up` to use a different host port, or set it
to `0` and use `docker compose -p plotroom-local port plotroom 8765` to look up the assigned port.
`GET /healthz` shows whether HTTP is running. `GET /readyz` checks all configured
projects, and `GET /readyz/<project>` checks one. A project that cannot serve its
ledger returns HTTP 503 on its readiness endpoint. A failed scheduled tick or action round,
such as a write that waits past SQLite's busy timeout, does not change readiness: the daemon
logs the failure with the loop's name and restarts that loop, after 5 seconds and then up to a
minute while it keeps failing. A missed tick runs when its loop restarts. Both probes apply the Host
allowlist. MCP calls use a project-scoped bearer.

An existing project is backed up with SQLite's online backup API before its
schema changes. Backups are private files under `migration-backups` in the data
directory, alongside the project databases. A restart at the current revision
creates no new backup.

If a backup fails or exceeds its 60-second deadline, or if a project file is
corrupt or stamped with a newer schema,
that project's readiness reports unavailable. Healthy projects remain usable.
A file already at the current schema starts serving after a check of its schema revision and
the data the opening snapshot reads. The rest of the file is checked in the background once the
project serves; if that check finds damage, the project's readiness turns unavailable and its
tools answer `unavailable`.
Inspect `docker compose -p plotroom-local logs plotroom` for the project and reason. Compose's
container health check uses `/healthz`, so it can stay healthy while an individual
project's `/readyz` endpoint returns 503. To restore a backup, stop the daemon
first and preserve the current database and its SQLite sidecars before replacing
it. Use a Plotroom version that supports the backup's schema.

## Run the Helm chart in local kind

Use a disposable cluster and an explicit kubeconfig. Build and load the image
locally before installing. From the checkout, the smoke helper installs the
chart, issues a fixture token, verifies the Service and project readiness, and
deletes the server pod. It checks that the replacement serves the same decision
with the same token.

```sh
cfg=$(mktemp -d)
cluster="plotroom-local-$(basename "$cfg" | tr '[:upper:].' '[:lower:]-')"
export KUBECONFIG="$cfg/config"
docker build --tag "plotroom:$cluster" .
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 120s
kind load docker-image "plotroom:$cluster" --name "$cluster"
helm lint deploy/helm --set tokenJob.enabled=true
helm template plotroom deploy/helm --set tokenJob.enabled=true
python3 deploy/helm/smoke.py --kubeconfig "$KUBECONFIG" --context "kind-$cluster" \
  --namespace plotroom-fixture --release plotroom --image-tag "$cluster"
```

The server pod's readiness probe uses `/healthz`, as Compose's health check does. The chart
runs one replica, so a probe on the aggregate `/readyz` would take every project out of the
Service when one project cannot open its ledger. Watch each project with `/readyz/<project>`.

The chart keeps the SQLite databases and instance token hashes in one
ReadWriteOnce claim. A replacement waits for the previous daemon to release
the data-directory lock before starting. Run the optional token Job against the same claim for
local verification. The Job leaves its bearer in a temporary 0600 file on
the claim. The smoke helper consumes the file without logging it and removes
the completed Job. To remove the entire disposable cluster, run
`kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"`.

### Mount project credentials

Create the referenced Kubernetes Secrets in the release namespace before installing
the chart. Supply Secret names and key names in the chart values.

```yaml
projects: [app-project, pat-project]
projectSecrets:
  app-project:
    github:
      repository: owner/repository
      app:
        clientId: Iv1.example
        installationId: 123456
        secretName: app-credentials
        key: app-key
    embedder:
      url: https://embedding.example.com/v1/embeddings
      model: example-model
      dimension: 384
      secretName: search-credentials
      key: api-key
  pat-project:
    github:
      repository: owner/another-repository
      pat:
        secretName: pat-credentials
        key: token
```

Each binding selects a key and projects it as a read-only file below
`/var/run/plotroom-secrets/<project>/`. The App key uses `github-app.pem`, the PAT
uses `github-token`, and the embedder key uses `embedder-key`. The chart places
the corresponding file paths in Plotroom's TOML. A missing Secret or selected
key prevents Kubernetes from starting the server pod. Helm rejects undeclared
projects, invalid mapping shapes, and a GitHub binding that supplies both App and PAT.
The daemon validates endpoint details such as the port when it reads the TOML.

Use an HTTPS embedding endpoint for a mounted bearer key. The server reads the
selected file for each embedding request. Keep private values in the Secrets
and use public settings in the chart values and endpoint URL.

#### Receive GitHub webhooks

The chart leaves the webhook receiver off. To turn it on for a project, add a `webhookSecret`
binding to its GitHub settings, naming an existing Secret and key, as for the token. The chart
mounts it as `github-webhook-secret` and sets `webhook_secret_file`. To let GitHub reach it,
enable the optional ingress, which routes only the exact path `/webhooks/github` to the server.
Its host must also be in `allowedHosts`, or the render fails, so the server's host check still
accepts it. TLS terminates at the ingress (`tlsSecretName`, or your ingress controller's
default), or at a tunnel or proxy in front of it.

```yaml
projects: [pat-project]
allowedHosts: [hooks.example.org]
projectSecrets:
  pat-project:
    github:
      repository: owner/another-repository
      pat:
        secretName: pat-credentials
        key: token
      webhookSecret:
        secretName: webhook-credentials
        key: secret
webhookIngress:
  enabled: true
  host: hooks.example.org
  className: nginx
  tlsSecretName: hooks-example-tls
```

Interval polling goes on as before. Leave `webhookIngress` off to reach the Service another way,
such as a tunnel running in the cluster.

### Verify scheduled backups locally

On the same disposable cluster, run the backup smoke helper in a fresh
namespace. It configures two projects and a separate backup claim, issues
fixture orchestrator tokens, and starts three Jobs from the suspended
CronJob's spec. It verifies the configured retention and opens each retained
copy through the SQLite migration entry point.

```sh
helm lint deploy/helm --set backup.enabled=true,backup.tokenSecret=fixture-token
python3 deploy/helm/backup_smoke.py --kubeconfig "$KUBECONFIG" --context "kind-$cluster" \
  --namespace backup-fixture --release backups --image-tag "$cluster"
```

With `backup.enabled` set, the server mounts the backup volume at `/backups`.
The server requires the configured backup directory to exist and be writable.
The scheduler mounts an existing Secret whose keys are the configured project
names and whose values are their orchestrator bearers. Each request backs up
the project identified by that bearer. The scheduler does not mount either
database or backup volume. Disabling it leaves the backup claim in place.
Delete the disposable cluster when finished.

### Verify the chart's local client and bridge configuration

Reuse the locally built image in the disposable kind cluster. The fixture
installs into a fresh namespace, reads the rendered TOML, consumes a private
bridge token handoff from the Job, and forwards the Service only on loopback.
It checks a bearer-authenticated snapshot with the configured Host, rejection
of unlisted Hosts and ports, and a scripted relay round trip through a bridge
process running outside kind.

```sh
uv run --locked python -m deploy.helm.bridge_smoke --kubeconfig "$KUBECONFIG" \
  --context "kind-$cluster" --namespace bridge-fixture --release bridge --image-tag "$cluster"
```

For a disposable client-acceptance install, use values such as these with the
locally loaded image tag. Each project listed in `bridge.projects` must also
appear in `projects`. That entry sets `via_bridge = true` and maps the selected
worker names to their exact relay addresses. Projects without a bridge entry
keep the existing behavior.

```yaml
projects: [bridge-fixture]
allowedHosts: [plotroom-fixture.example.test:8765]
bridge:
  projects:
    bridge-fixture:
      board: bridge-fixture-board
      workers:
        fixture: fixture-peer
tokenJob:
  enabled: true
  project: bridge-fixture
  role: bridge
```

`allowedHosts` adds literal DNS or IPv4 authorities to the built-in loopback
and Service allowlist. Include the exact port when the client sends one.
Forward the local Service on `127.0.0.1`. A client that needs the custom
authority can set the explicit `Host` header while connecting to the forward.
For the bridge, use the numeric loopback `/mcp` URL, the matching `--board`,
and the Job's project-scoped bearer in `PLOTROOM_TOKEN`. Use a separately
issued project bearer for the HTTP snapshot client.

The smoke consumes and removes the Job's private handoff file without
printing it. Keep real-client acceptance separate from the scripted smoke.

## Verify the Switchboard bridge locally

Build a fixture image and pass the smoke helper a fresh Compose project name.
It checks project readiness and an authenticated snapshot, then restarts the
Compose service and verifies that the same bearer still works and a fixture
decision persists. It also uses a scripted relay to verify durable delivery
before acknowledgment, deduplication after a bridge restart, and an outbound
delivery. It removes the fixture Compose volume on exit.

```sh
docker build --tag plotroom:bridge-local .
uv run --locked python deploy/bridge_smoke.py --image-tag bridge-local \
  --project "plotroom-bridge-$(date +%s)-$$"
```

For an explicit local fixture, set `via_bridge = true` and `board = "fixture-board"` in the
server project's `switchboard` table. Set `switchboard_address` for each participating worker.
On the relay machine, make `switchboard-relay` available on PATH or pass a relay command with
`--relay-command`. Configure `PLOTROOM_TOKEN` with that project's bridge bearer and, from the
checkout, run `uv run --locked plotroom bridge --url http://127.0.0.1:8765/mcp --board fixture-board`.
The daemon retains outgoing Switchboard actions until the bridge completes a
lease. The relay receives the same action key on each delivery attempt.
Lane-pinned budget stops require a local lane fence. A bridged project reports
these as failed actions for operator attention.
