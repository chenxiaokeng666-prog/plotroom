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

## What you get

**Coordinate the work.** The orchestrator gives each worker a lane (a branch and its work items)
with `lane_start`. Workers `claim` the paths they plan to change, with a reason. Overlapping
claims, and PRs that touch another lane's claims, become items for the orchestrator before the
work collides. `next` pages through one ranked attention queue for your role: overlaps, lanes
waiting on the orchestrator, PRs ready to merge, stale questions and missing action routes.
`wait` blocks until something you can see changes. `snapshot` summarizes the board or reads one lane in full,
so a fresh chat picks up where the last one stopped.
*Also: `lane_update`, `release`, `claims`, `overlaps`, `ack`, `lane_archive`.*

**Merge safely.** `merge_gate(pr)` returns `MERGE` or `REFUSE` for the exact PR head, with its
reasons and how old its evidence is. It checks the PR's checks, review threads, main's CI, base
freshness, overlaps and closing keywords, and can require a completed Kodus review. The verdict
is advisory: a person or a clerk session does the merge. A refusal someone can act on goes to
the owning worker, or to the orchestrator for a PR no lane owns. During a deploy window,
`freeze` makes `merge_gate` refuse every PR until `unfreeze`. Like every verdict, that is
advice: it does not stop anyone from merging outside the gate.
*On main, coming in the next release:* `prs` lists the project's PRs with their merge state, who
merged them and whether auto-merge was armed. When main goes red, a `main_red` item names the
failing jobs with log excerpts, and `ci_log` pages through each job's kept log.

**Keep promises.** `lane_ready` attaches a post-merge checklist to a PR and its head. After that
head merges, the lane stays open until each step is recorded with `checklist_done`. A `trigger`
fires once or every time a condition comes true, such as a PR merging, main going green with its
images built, or a checklist emptying. It can message a worker, notify the orchestrator, mark a
lane or propose archiving it.
*On main, coming in the next release:* when a lane's PR merges, its worker is told once, in its
own channel ([lane merge notices](docs/lane-merge-notices.md)).

**Keep your word, exactly.** `decide` records a decision word for word, with where you said it
and the tickets it governs, and `decisions` lists them. `ask` tracks a question tied to a GitHub
issue comment and flags it when it goes stale. `goal_set` saves a rule such as "every open issue
in milestone 1 has an owner", and `goal` checks it against GitHub's issues and lists what is
missing.

**And the rest.**
- `brief` drafts a worker's handoff from the ticket's full text and the paths other lanes have
  claimed.
- `search` covers messages, turn reports, decisions, asks, issue comments and PR bodies. It uses
  full-text search by default, and search by meaning when you configure an embedding endpoint.
- `budget_open` records a run's spend cap. With a usage meter (OpenRouter is the first), Plotroom
  raises items at 50%, 80% and 100%, and queues a stop request for the lane at 100%.
- *On main, coming in the next release:* the GitHub token can be a 1Password reference
  ([`token_ref`](docs/secret-manager-reference.md)), so it sits in neither the environment nor a
  file.

Every token is bound to one project and one role: `orchestrator`, `clerk`, `worker:<name>`,
`drain` or `bridge`. Every role sees every tool. Each call is checked against the caller's role,
and anything not allowed is refused with `forbidden`.

## A session, in a few calls

This is a real run against a local daemon, trimmed to the fields that matter. The orchestrator
starts two lanes, and both workers reach for the same fixture.

```text
orchestrator  lane_start(lane="api",   worker="api",   branch="feat/user-endpoint", work_items=["#12"], request_id="start-api")
orchestrator  lane_start(lane="tests", worker="tests", branch="test/user-fixtures", work_items=["#13"], request_id="start-tests")
api           claim(lane="api",   globs=["src/api/users.py", "tests/fixtures/user.json"], reason="add the email field", request_id="claim-api")
tests         claim(lane="tests", globs=["tests/fixtures/user.json"], reason="regenerate fixtures", request_id="claim-tests")
```

Before either lane has opened a PR, the orchestrator's `next()` has the collision at the top:

```json
{
  "ok": true,
  "data": {
    "cursor": 5,
    "items": [
      {
        "id": "item_4",
        "kind": "claim_overlap",
        "state": "open",
        "context": {
          "lanes": ["api", "tests"],
          "claims": [
            {"lane": "api", "glob": "tests/fixtures/user.json", "reason": "add the email field"},
            {"lane": "tests", "glob": "tests/fixtures/user.json", "reason": "regenerate fixtures"}
          ]
        },
        "suggested_actions": ["Coordinate the lane claims"]
      }
    ]
  }
}
```

You settle it, the orchestrator records your words, and the tests lane steps back. The overlap
clears on its own, and the next `next()` returns `{"cursor": 8, "items": []}`. In these short
lines, `→` shows the result's `data`, except for the refusal at the end.

```text
orchestrator  decide(who="maintainer", exact_words="api owns user.json; tests waits for it",
                     where_ref={"kind": "chat", "ref": "fixture-chat-1"}, governs=["#13"], settles=[],
                     request_id="decide-fixture")
              → {"decision_id": "dec_01a23059-…"}
tests         release(lane="tests", globs=["tests/fixtures/user.json"], request_id="release-tests")
```

Later the tests worker needs an answer. The orchestrator is blocked in `wait`, passing the cursor from
its last `next()`, and it wakes the moment the worker asks:

```text
tests         lane_update(lane="tests", waiting_on="orchestrator", request_id="ask-orch")
orchestrator  wait(cursor=8, timeout=30) → {"cursor": 9, "item": {"kind": "lane_waiting", "subject_ref": "tests",
                                            "suggested_actions": ["Reply to the worker"]}}
```

If nothing changes before the timeout, `wait` returns `"item": null` and a cursor to pass to the
next call.

Then the orchestrator's chat compacts. A fresh one recovers the lane and your exact words:

```text
orchestrator  snapshot(lane="tests") → {"id": "tests", "branch": "test/user-fixtures", "work_items": ["#13"],
                                        "state": "active", "waiting_on": "orchestrator", "pr": null}
orchestrator  decisions()            → {"decisions": [{"who": "maintainer", "exact_words": "api owns user.json; tests waits for it",
                                        "where_ref": {"kind": "chat", "ref": "fixture-chat-1"}, "governs": ["#13"]}]}
```

And a worker can't take the orchestrator's job:

```text
api           lane_start(...) → {"ok": false, "error": {"code": "forbidden",
                                  "message": "role 'worker:api' may not execute lane_start"}}
```

Every write takes a `request_id`. Retrying a call with the same `request_id` for the same role
is safe. `claims(lane="api")` lists a lane's path claims.

![Selected output from a local Plotroom run. Both the api and tests lanes claim tests/fixtures/user.json. The orchestrator's next call returns an open claim_overlap item.](docs/assets/claim-overlap.png)

## Quick start

You need macOS or Linux, [uv](https://docs.astral.sh/uv/) 0.13.8 or newer, and Python 3.14.
Plotroom needs SQLite 3.51.3 or newer, or the patched 3.44.6 or 3.50.7 backports.
`--managed-python` gives you a uv-managed Python that has a compatible SQLite.

**1. Install.**

```sh
uv tool install --python 3.14 --managed-python plotroom
```

Or run it without installing: write `uvx --python 3.14 --managed-python plotroom` wherever the
steps below say `plotroom`, including in the client snippets. If
uv already has an older Python 3.14, `uv python install 3.14 --upgrade` gets the latest patch
release.

**2. Describe your project.** Save this as `~/.config/plotroom/config.toml`, the default config
location. Add one `workers` table for each worker session.

```toml
[projects.myapp.workers.claude-1]
[projects.myapp.workers.codex-1]
```

The ledger goes in `~/.local/share/plotroom`, and the daemon listens on `127.0.0.1:8765`. To
change the port, set `port` at the top of the file. `port = 0` picks a free one, and local
clients still find it. GitHub reads, which `merge_gate`, `prs`, checklists and goals need, are
set up in [Features and configuration](docs/features.md#local-github-reads).

**3. Start the daemon** and leave it running:

```sh
plotroom serve
```

**4. Issue a token for each role.**

```sh
plotroom token issue --project myapp --role orchestrator
plotroom token issue --project myapp --role worker:claude-1
plotroom token issue --project myapp --role worker:codex-1
```

Each command prints `{"token_id": "…", "token": "…"}` once. Plotroom saves the bearer `token` in
`~/.config/plotroom/tokens.json` for local clients. Keep it private. Clients only need the
`token_id`.

**5. Connect Claude Code.** In the session's working directory, run this with the `token_id`
for that session's role:

```sh
claude mcp add plotroom -- plotroom connect --stdio --existing-local --token-id ORCHESTRATOR_TOKEN_ID
```

`claude mcp add` saves the entry for the directory it runs in. Give each Claude session its own
working directory, such as its own worktree, and register that role's token there. A second
session started in the same directory would connect with the first one's role.

**6. Connect Codex.** Add this to `~/.codex/config.toml`:

```toml
[mcp_servers.plotroom]
command = "plotroom"
args = ["connect", "--stdio", "--existing-local", "--token-id", "CODEX_1_TOKEN_ID"]
default_tools_approval_mode = "approve"
```

Codex needs an approval mode for Plotroom's tools. Without one, `codex exec` refuses every call
with `MCP tool call requires approval, but approval policy is never`. To approve tools one at a
time instead, give each tool its own table:

```toml
[mcp_servers.plotroom.tools.claim]
approval_mode = "approve"
```

To start a second Codex worker with its own token, override the arguments when you launch it:
`codex -c 'mcp_servers.plotroom.args=["connect", "--stdio", "--existing-local", "--token-id", "TOKEN_ID"]'`.

**7. Check it.** Ask each session to call `snapshot`. `data.project` should be `myapp`.

About the `connect` flags:
- `--existing-local` connects only to a daemon that is already running on this machine, with a
  token stored locally. It never starts one, so start `plotroom serve` first. Without the flag,
  `connect` starts a daemon on demand. The flag is not yet listed in `plotroom connect --help`.
- `--token-id` picks the client's token. You can leave it out only when this data directory has
  a single local token.
- If your client can't find `plotroom`, use the absolute path that `command -v plotroom` prints.

### Try it without credentials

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

### Other ways to run it

- **From a checkout**, to run the code on `main`: see [Running Plotroom](docs/running.md#run-your-own-local-instance).
- **Hosted**, as a container or on Kubernetes. Hosted instances serve MCP over HTTP with a
  project-scoped bearer. See [Running Plotroom](docs/running.md) for Docker Compose and the Helm
  chart on kind.

  ```sh
  docker pull ghcr.io/mgd43b/plotroom:0.1.1
  helm pull oci://ghcr.io/mgd43b/charts/plotroom --version 0.1.1
  ```

- **Over a Switchboard relay**, for workers that talk through one: `plotroom bridge`. See
  [Running Plotroom](docs/running.md#verify-the-switchboard-bridge-locally).
- **`plotroom watch --existing-local --token-id TOKEN_ID`** waits for the next board change you can
  see and prints it. It's a way for a session to sleep until there is something to do.

## Status

Plotroom is young and usable today. Version 0.1.1 is a [GitHub release], a [PyPI package], a
[GHCR image] with native `linux/amd64` and `linux/arm64` variants, and a public
[Helm OCI chart](https://github.com/users/mgd43b/packages/container/charts%2Fplotroom/1666409399)
that pins that image.

**Works in 0.1.1:** lanes, claims and overlaps, `next` and `wait`, `merge_gate`, post-merge
checklists, triggers, decisions, asks and goals, briefs, search and spend caps.

**On main, coming in the next release:** `prs` and merge records, red-main reports with `ci_log`,
lane merge notices, and the 1Password `token_ref`. They were built in
[#290](https://github.com/mgd43b/plotroom/pull/290). Their issues stay open until each is
verified.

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

[GitHub release]: https://github.com/mgd43b/plotroom/releases/tag/v0.1.1
[PyPI package]: https://pypi.org/project/plotroom/0.1.1/
[GHCR image]: https://github.com/users/mgd43b/packages/container/plotroom/1666102245

<a id="track-openrouter-spend"></a>

## Documentation

| Doc | What's in it |
|---|---|
| [Running Plotroom](docs/running.md) | From a checkout, Docker Compose, the Helm chart on kind, backups, the Switchboard bridge |
| [Features and configuration](docs/features.md) | GitHub reads, the merge gate, Kodus review, briefs, checklists, operator goals, search |
| [Lane merge notices](docs/lane-merge-notices.md) | Telling a worker its PR merged, and the routes to reach it |
| [Secret-manager references](docs/secret-manager-reference.md) | Naming the GitHub token by a 1Password reference |
| [OpenRouter spend](docs/openrouter-spend.md) | Metering a run's spend against its cap |
| [Releasing and publishing](docs/releasing.md) | Maintainers: publishing and checking the Helm chart |
| [Auto-merge and the Merge gate](docs/auto-merge.md) | How this repository's own PRs reach `main` |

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
