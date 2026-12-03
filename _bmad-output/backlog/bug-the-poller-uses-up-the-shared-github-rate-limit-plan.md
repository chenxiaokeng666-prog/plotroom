---
title: 'Keep a floor under the shared GitHub rate limit'
type: bugfix
ticket: '12'
created: '2026-12-03'
status: in-review
baseline_revision: 'b5e935d82342488c99ea762143b3460544b46729'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: []
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The GitHub poller backs off only when `X-RateLimit-Remaining` is `0`, so it spends the whole hourly budget that every token of the same user shares (about 100 requests a minute at `poll_seconds = 60`). Other clients of the account were starved (Release Please failed three times on 2026-12-03). Nothing in the logs says what a cycle spent or what is left.

**Approach:** One per-project `RateBudget` records every response's core-bucket headers and counts requests at the two read choke points (`PullRequestFetcher.pages`, `GitHubReadClient._read`). A configurable floor (default 20% of the limit) drives two lines: below twice the floor, optional reads are skipped; below the floor, the poller holds, as a third `fetch_retry` row beside `PULL_REQUESTS` and `DETAILS`, until `X-RateLimit-Reset`. During a hold only a gate-only pass runs, and only while a merge verdict exists. Each cycle logs its request count and the last remaining seen.

## Boundaries & Constraints

**Always:** reuse the cooldown rows, evidence windows and ETag/304 paths; a hold never calls `set_github_error` (the gate must see stale evidence, not an unavailable GitHub); the floor applies to the core bucket only (GraphQL is a separate bucket); fail closed on old evidence as today; American English; public repository, so no private names or hosts.

**Never:** a second cooldown mechanism; changing the evidence windows or the merge gate's rules; touching `~/.config/plotroom`; a hold that doubles `next_backoff`.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Above 2x floor | remaining 4000, limit 5000 | normal cycle, spend line logged | none |
| Between floor and 2x floor | remaining 1500 | optional reads (deployments, Kodus, merge-commit backfill, kept logs) skipped; gate reads continue | none |
| Below floor | remaining 900, reset in 40 min | hold row saved until reset; one log line with the reset time; no further requests except gate-only passes | none |
| Hold, merge verdict live | an open PR has a `merge_ready` item | gate-only pass at the normal cadence, stopping at floor/4 | below floor/4 the pass is skipped too |
| Hold ends | reset time passes | next cycle is a normal cycle | the row expires at the reset |
| Board or gate read during hold | evidence older than the window | last state returned with its age; gate refuses as stale | no `github_unavailable` |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/budget.py` (new) -- `RateFloor`, `RateBudget`: `observe(response)`, `spend()`, `floor`, `optional_ok()`, `holding()`.
- `src/plotroom/adapters/github/__init__.py` -- `PullRequestFetcher.pages` observes; `GitHubPoller.poll/run` honor the hold row, log the spend line, run gate-only passes.
- `src/plotroom/adapters/github/read.py` -- `GitHubReadClient._read` observes (covers 304s).
- `src/plotroom/adapters/github/details.py` -- `cooling_down(essential=)`, optional-read skips in `poll`, `_report_red_main`, `_keep_owned_pull_logs`, `_backfill_merge_shas`; gate-only mode of `_poll_resources`.
- `src/plotroom/adapters/github/deployments.py`, `ticket_tree.py` -- optional/hold checks.
- `src/plotroom/core/github.py` -- `RATE_FLOOR = "rate_floor"` resource name.
- `src/plotroom/app/config.py`, `serve.py` -- `rate_floor` setting and wiring.
- `src/plotroom/core/snapshot.py`, `core/ledger.py` -- board `github` summary gains `as_of` age and a `holding` note.
- `docs/running.md`, `tests/test_github_rate_floor.py` (new).

## Tasks & Acceptance

**Execution:**
- [ ] `budget.py` -- budget object -- one place for counts, remaining, reset, floor math
- [ ] `__init__.py`, `read.py` -- observe responses -- AC2
- [ ] `__init__.py`, `details.py`, `deployments.py` -- hold row, optional-read skips, gate-only pass -- AC1
- [ ] `config.py`, `serve.py` -- per-project `rate_floor` -- AC1
- [ ] board summary -- age marking -- AC3
- [ ] tests -- fail on main, pass on the fix -- AC4
- [ ] `docs/running.md` -- shared limit, floor, GitHub App alternative -- AC4

**Acceptance Criteria:** the ticket's four criteria, verbatim.

## Implementation Notes

Default floor decision: `"20%"` of `X-RateLimit-Limit` (1,000 of 5,000). It leaves roughly 16 requests a minute for other clients over the hour, enough for Release Please, `gh` and a few CI jobs, and costs the poller the last fifth of the hour only. A share scales to a GitHub App's larger limit; a count (`rate_floor = 1500`) is also accepted. Optional reads stop at twice the floor so the gate reads, the most useful ones, are the last to go. No new knob for the second line.

Start-up decision (from the trial, 2026-12-03): a start-up pass spent about 220 requests in two minutes, so the floor is checked inside the pass (between list pages and between pull request heads), not only per cycle; a cold store with nothing to keep fresh skips polling during a hold. Spreading the walk over several cycles was not added: the open-PR rotation already reads at most 17 active and 2 terminal pull requests per pass and records attempts, so the pull requests a stopped pass did not reach come first next time. On-demand reads are counted by caller (`confirm_gate`, `read_pull_head`, `ticket_tree`) and obey the floor, except the gate's confirm and the ticket tree, which stop at the reserve (a quarter of the floor).

## Plan Change Log

## Review Triage Log

## Verification

**Commands:**
- `uv run pytest tests/test_github_rate_floor.py` -- expected: pass
- `uv run pytest tests/test_github.py tests/test_github_details.py` -- expected: pass
- `uv run ruff check . && uv run pyright` -- expected: clean
