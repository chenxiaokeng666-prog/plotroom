---
id: 12
type: bug
title: "The poller uses up the shared GitHub rate limit"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "355"
remote: "https://github.com/mgd43b/plotroom/issues/355"
tracker_status: done
---

# The poller uses up the shared GitHub rate limit

## Description

A personal access token's REST limit, 5,000 requests an hour, is shared by every token and OAuth app of the same user: the `gh` CLI, other tools, and CI jobs that run with that user's token. Plotroom's GitHub poller backs off only when GitHub refuses a request, with `X-RateLimit-Remaining: 0` or a `Retry-After` (`GitHubRateLimited` and `GitHubPoller._fail` in `src/plotroom/adapters/github/__init__.py`); it keeps no reserve of its own. Until then it spends whatever the hour has left. In a trial on 0.2.5 with `poll_seconds = 60` against an active private repository, the daemon used about 100 requests a minute, the whole hourly budget. Everything else on the account was starved: this repository's Release Please job failed on the rate limit three times on 2026-12-03 and delayed the 0.3.0 release by about two hours. Nothing in Plotroom's logs says how many requests a cycle made or how many were left, so the cause took outside measurement to find.

## Reproduction

1. Run `plotroom serve` with a user token, `poll_seconds = 60`, on a repository with several open PRs and an active CI.
2. Watch `GET /rate_limit` for the same user: `core.remaining` falls by about 100 a minute.
3. Within the hour another client of the same user (`gh`, or an Actions job using that user's token) gets `API rate limit exceeded`.

Expected: Plotroom leaves a configurable share of the hour's budget for other clients, and says in its logs how much it spends.

## Cause Hypothesis

The poller has no budget of its own. It reads until GitHub refuses, and its only signal is `remaining == 0`. A floor check after each response, deferring optional reads (deployments, Kodus, merge-commit backfill, kept logs) and then whole cycles when `X-RateLimit-Remaining` is under the floor until `X-RateLimit-Reset`, would leave headroom without losing correctness. Readings stay stale for a while instead of failing.

## Acceptance Criteria

1. **A floor is kept**
   **Given** a configured floor (a request count or a share of the limit, with a default that leaves room for other clients)
   **When** a response shows `X-RateLimit-Remaining` at or under the floor
   **Then** the poller makes no further requests until the limit resets, except those needed to keep a merge verdict from going stale past its evidence window, and it logs one line saying so with the reset time
2. **Spend is visible**
   **Given** a running daemon
   **When** a poll cycle ends
   **Then** a log line gives the cycle's request count and the last `X-RateLimit-Remaining` seen, so an owner can tune `poll_seconds`
3. **Stale, not wrong**
   **Given** the poller is holding back under the floor
   **When** a client reads the board or the merge gate
   **Then** it gets the last known state, marked with how old it is, and the merge gate fails closed on evidence that is too old, as it does today for an unavailable read
4. **Tests and docs**
   **Given** the test suite and `docs/running.md`
   **When** a reader looks up the rate limit
   **Then** tests cover 1 to 3, and the docs explain the shared per-user limit, the floor, and the GitHub App alternative, which has its own limit

## References

- rate-limit handling: src/plotroom/adapters/github/__init__.py (`GitHubRateLimited`), src/plotroom/adapters/github/read.py
- the starved release runs: https://github.com/mgd43b/plotroom/actions/runs/47161858146, https://github.com/mgd43b/plotroom/actions/runs/47173909048

## Notes

- Decision: 2026-12-03, filed on mgd43b's go-ahead: "Yes, file it".
- Done: 2026-12-03, verified live on 0.3.1 with a GitHub App credential at `poll_seconds = 300`. Three cycles logged 199, 182 and 186 requests, with the remaining count at 5452, 5290 and 5123 of 6300, well above the default floor of 1,260. No hold line; no on-demand clause because no client was connected (the clause is omitted at zero). The hold path is covered by `tests/test_github_rate_floor.py` and was not triggered live. Built in https://github.com/mgd43b/plotroom/pull/357 and https://github.com/mgd43b/plotroom/pull/358; issue #355 closed.
- [Closing comment for the trial and test coverage](https://github.com/mgd43b/plotroom/issues/355#issuecomment-7393123868)
