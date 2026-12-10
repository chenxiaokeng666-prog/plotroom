---
title: "Wake GitHub polling from signed webhooks"
type: feature
ticket: '26'
created: '2026-12-10'
status: built
baseline_revision: '9ca4cb49b1a95540dc68acf2a11198ca523967f3'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/tickets/story-wake-github-polling-from-signed-webhooks.md'
  - '{project-root}/_bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md'
  - '{project-root}/AGENTS.md'
  - '{project-root}/CONTRIBUTING.md'
---

<frozen-after-approval reason="human-owned intent">

## Intent

**Problem:** Plotroom sees GitHub changes only at its poll interval (300 s in a trial on a private consumer repository). A self-hosted instance behind a tunnel wants prompt updates without giving up polling.

**Approach:** One opt-in `POST /webhooks/github` route verifies `X-Hub-Signature-256` over the bounded raw body, routes the delivery to the projects whose key verified and whose repository matches, and queues a coalesced, rate-capped hint. The project's own poller task turns the hint into a targeted read through the existing fetchers and writer. A delivery body is never a fact.

Approval: the coordinator's lane brief (2026-12-10) assigns this scope as one `feat:` PR; it stands in for checkpoint 1, as with the sibling plans in this folder. The plan is above 1,600 tokens and is kept whole.

## Boundaries & Constraints

**Always:** the poll is the only source of GitHub facts; forced reads run in the poller task, serialized with scheduled reads; the interval deadline is fixed before forced work; every forced request passes the rate floor (`holding()`), never spends the gate reserve, and counts against 30 requests and 6 starts per project per rolling minute; keys resolve away from request handling; secret, signature and body never reach a log, response or record.

**Never:** write anything from a delivery body; move the PR list cursor from a scoped read; start a full list walk from forced work; let a forced poll touch `_note_cycle*`, the measured period or the JUnit rotation; create a webhook on any repository.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected | Error handling |
|---|---|---|---|
| Disabled | no key configured | 404, no bearer needed | — |
| Bad signature header | absent, repeated, malformed | 401, body unread | rejected counter |
| Oversized | well-formed header, >2 MiB declared or streamed | 413 | no parse, no read |
| Wrong key | digest matches no configured key | 401 | no parse |
| `ping` | verified | 200 empty | no work |
| Unknown event | verified | 202 empty | no parse |
| Malformed JSON | verified supported event | 400 empty | not queued or cached |
| Unknown repo / other key / eligible | verified | identical 202 empty | work only for eligible |
| No or invalid delivery ID | verified work | 202 | nothing scheduled |
| Redelivery | seen ID (24 h, 4,096) | 202 | no second poll |
| Burst | same target within 1 s | one poll | absorbed counter |

</frozen-after-approval>

## Code Map

- `src/plotroom/app/config.py` `_github_projects`, `_token_ref` -- add `webhook_secret_file` / `webhook_secret_ref` / env `PLOTROOM_<P>_GITHUB_WEBHOOK_SECRET`; one source per project; env-name collisions refused.
- `src/plotroom/adapters/github/webhook.py` (new) -- signature parse and constant-time verify over every key, event classification into targets, `WebhookKeys` (background resolution via `SecretResolver`, file or env), `GitHubWebhookReceiver` ASGI app and counters.
- `src/plotroom/adapters/github/wake.py` (new) -- `WakeQueue`: delivery-ID cache, fixed 1 s windows, 64 pending targets, rolling caps, `ForcedAllowance`, `ForcedReadStopped` (plain `Exception`, outside `_READ_ERRORS`).
- `src/plotroom/adapters/github/budget.py` -- `RateBudget.admit()` checks the forced allowance context before a request; called in `read.py` `GitHubReadClient._read` and `__init__.py` `PullRequestFetcher.pages`.
- `src/plotroom/adapters/github/__init__.py` `GitHubPoller.run` -- replace `_sleep(delay)` with a wait that runs forced batches until the fixed deadline; tests patch `_sleep`, so the plain path keeps calling it.
- `src/plotroom/adapters/github/details.py` -- `forced_poll(client, targets)`: PR read via `apply_pull_read` (new ledger `commit_github_pull_read`), then reload the `PullRequest` and run checks plus `_poll_pull_details`; threads only; checks with statuses for a projected head; `MAIN`/`MAIN_CI`; issues, comments, ask histories, issue tree; one deployment; repository-wide = incremental list poll (skipped when a walk is due) plus `poll()`. Skip `_sweep_unread_heads`, `_drain_held_merges`, refusal forgetting and JUnit offsets.
- `src/plotroom/adapters/github/deployments.py` -- `poll_deployment` reads `/deployments/{id}` then `_poll_statuses`.
- `src/plotroom/core/ledger.py` `_aged`, `src/plotroom/core/github.py` `GitHubSummary`, `src/plotroom/core/snapshot.py` -- `last_webhook_poll_at`, process-scoped like `holding_until`.
- `src/plotroom/adapters/mcp/server.py` `_AccessMiddleware`, `build_app` -- exact path after the host check, before bearer auth; `webhook` ASGI parameter.
- `src/plotroom/app/serve.py` -- wire keys, queues, receiver.
- `deploy/helm/` -- `projectSecrets.<p>.github.webhookSecret` (existing Secret name and key) and optional `webhookIngress`; `docs/running.md`, `docs/features.md`, `README.md`.

## Tasks & Acceptance

**Execution:**
- [x] config, wake queue, receiver, budget guard, poller loop, scoped reads, health, middleware, wiring
- [x] `tests/test_github_webhooks.py` -- matrix rows, routing, coalescing, caps, dedup, logs, targets, health
- [x] chart, chart tests, docs and docs check

**Acceptance Criteria:** the ticket's criteria 1–8; criterion 9 runs after release.

## Implementation Notes

- Forced list polls keep the cursor's generation, so hints never bring a full walk forward.
- A delivery that would push the queue past 64 pending targets is dropped whole and its ID is not recorded, so a redelivery can still get in. A batch taken while the project cools down is dropped; the interval covers it.
- A forced repository-wide pass skips the merge-SHA backfill, kept job logs, held merged PRs, the unread-head sweep, refusal forgetting and the JUnit rotation. On a busy repository it usually reaches the 30-request cap before the PR details; the interval covers the rest.
- `ReadInterrupted` (core) lets a stop during head-merge confirmation abort the commit instead of recording an unconfirmed move.
- Verification: full suite green twice after the review patches (3,309 passed); one earlier run had a single failure in `tests/test_serve_http.py::test_sigterm_closes_the_open_project_file`, a daemon with no GitHub project that this change cannot reach, which passed five times alone. Reported to the coordinator as a flake. Local replay against the built wheel: signed repository- and App-format `pull_request` deliveries returned 202 and projected the fixture's heads with `last_webhook_poll_at` within 5.5 s of a 3,600 s interval; `ping` 200; forged 401 with no GitHub request and no poll; the secret and signatures appear in no log or data file.

## Review Triage Log

Pass 1, quick lens: 8 findings. medium 5, low 2, false 0, maybe-false 0, rejected 1 (low).

| # | Finding | Verdict | Route | Evidence |
|---|---|---|---|---|
| 1 | Targeted Kodus and deployment reads ignore the optional-read deferral | medium | patch | `poll()` sets `live` under twice the floor and skips deployments; `_forced_pull` and `_forced_reads` read both unconditionally. |
| 2 | A forced stop during head-merge confirmation is swallowed and the PR still commits | medium | patch | `Ledger._confirmed_head_merges` wraps `read` in `suppress(Exception)`; the gathered tasks inherit the admission context, so a cap stop becomes an unconfirmed move. |
| 3 | A scheduled cycle that commits nothing still absorbs a pending repository-wide hint | medium | patch | `cycle_started()` runs before `poll()`; `after_pull` runs only when the poll committed. |
| 4 | The cooldown is not re-checked before each forced request | medium | patch | `ForcedAllowance.admit` checks deadline, floor and cap only; another task can record a cooldown mid-batch. |
| 5 | With no `RateBudget`, forced work has no allowance | low | reject | Production always passes a budget (`serve.py`); unreachable outside tests, and the fix adds a branch. |
| 6 | One batch reads a head's checks twice | low | patch | `_forced_main` reads main's head checks and the `CHECKS` loop reads the same SHA again; a direct skip set fixes it. |
| 7 | Daemon tests wait with fixed timeouts and sleeps | medium | patch | CONTRIBUTING.md requires the `tests/patience.py` helpers; fixed waits flake on a loaded machine. |
| 8 | No regression for criterion 2's restart case or criterion 5's blocked read | medium | patch | No test restarts with pending hints lost or blocks a GitHub read during a forced poll. |

## Design Notes

The ticket (`story-wake-github-polling-from-signed-webhooks.md`, beside this plan) holds the acceptance criteria and the event-to-read table; read it in full. AD-19 in the architecture spine binds the response codes.

- **Response ladder**, in order: host check (existing 421) → method not POST: 405 → signature header count and shape (`sha256=` + 64 hex, exactly one header): 401, body unread → declared `Content-Length` over 2 MiB: 413 → bounded read from raw ASGI `receive` (streamed bodies included): 413 → HMAC-SHA256 against every resolved key, `hmac.compare_digest` for each, no early exit: 401 when none matched → `X-GitHub-Event` `ping`: 200 → event outside the table: 202, no parse → body not a JSON object: 400, nothing queued or cached → `repository.full_name` lowercased; eligible = verified projects whose repository matches → none: 202 → `X-GitHub-Delivery` not a UUID: 202 → per eligible project, classify and offer to its queue → 202. Every non-error answer is an empty body, so unknown, unmatched and eligible deliveries look the same.
- **Layering:** the receiver and queue live in `adapters/github`; `adapters/mcp` gets only an ASGI callable through `build_app(webhook=...)`; `app/serve.py` wires them. `_AccessMiddleware` sends the exact path `/webhooks/github` to that callable (or 404 when it is None) right after the host check, and never sets `scope["state"]["plotroom"]` for it.
- **Keys:** `WebhookKeys` holds per-project sources (env var name, file path, or reference plus resolver). A background task per configured project resolves the key with retry and backoff (start 30 s, cap 5 min); the receiver reads only resolved bytes. An unresolved key fails closed for that project. Enabled means at least one project has a source.
- **Targets** (frozen dataclass `kind`, `key`): `pull` n, `reviews` n, `checks` sha, `status` sha, `main`, `issues`, `deployment` id, `repository`. Missing or invalid identifiers fall back to `repository`. `push`: tag refs and confirmed nondefault branches are ignored; the default branch, an unrecorded one, or a payload `repository.default_branch` that differs from the recorded one gives `main`. The queue caches the recorded default branch, refreshed by the poller after each pass, so classification needs no store read. `issue_comment` on a PR, and repository `label`, give `repository`; a delivery without `repository` is ignored. `check_run`/`check_suite`/`status` on a SHA that is neither a projected PR head nor main's head run `repository` at execution time.
- **Queue:** `offer(delivery_id, targets)` is synchronous, so check-and-record is atomic. Seen ID: duplicate. A target already pending (open window or a closed, unstarted batch): absorbed. 64 pending: dropped, ID not recorded. Otherwise it joins the open window, or opens one ending 1 s later. `take(now)` closes an expired window into the ready batch and returns it when a start and at least one request remain in the rolling minute. A scheduled cycle absorbs a pending `repository` target. The queue sets an `asyncio.Event` on change and exposes the next time it needs attention.
- **Poller loop:** after a scheduled cycle, fix `deadline = now + delay`, then loop: deadline reached → next cycle; else take a batch and run it under a `ForcedAllowance` that stops at the cap, at `holding()`, or when the deadline passes; else wait on the queue event with a timeout to the earlier of deadline and the queue's next time. With no queue, call `_sleep(delay)` as today. Forced work waits until the first full walk of the process has finished. A forced poll checks `details.cooling_down()` first, records `last_webhook_poll_at` when it starts, and never calls `_note_cycle*`.
- **Stop signal:** `ForcedReadStopped(Exception)` is raised by `RateBudget.admit()` before a request; it is outside `_READ_ERRORS` and the GitHub error types, so `_refresh` writes nothing for the interrupted resource and the forced poll catches it at the top. Spend is tagged with `budget.calling("webhook")`.
- **Health:** `Ledger.set_github_webhook_poll(at)` keeps the process-scoped time; `_aged` copies it into `GitHubSummary.last_webhook_poll_at`, and `render_snapshot` adds it to the `github` summary when set. `/readyz` is unchanged.
- **Counters** (per receiver, logged on each delivery with the outcome): received, verified, rejected, forced polls started, absorbed. A log line carries the event name only when it is in the table or `ping` (else `other`), the delivery ID only when it is a UUID, and the outcome.

- **This machine:** a live trial runs a Plotroom daemon here. Never stop, restart or reconfigure a daemon you did not start, never read or write `~/.config/plotroom`, and make every test or replay that starts `plotroom serve` use an explicit config, a temporary data directory and port 0, and stop it. Do not commit or push; the lane does that after review.

## Verification

**Commands:**
- `uv run pytest -n auto` -- pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && uv run python tests/depcheck.py` -- clean
- Local replay against the built wheel with a loopback GitHub fixture, an explicit `--config`, a scratchpad data directory and port 0 -- signed replays project fixture facts and `last_webhook_poll_at` before the interval; a forged replay returns 401 and starts no poll.
