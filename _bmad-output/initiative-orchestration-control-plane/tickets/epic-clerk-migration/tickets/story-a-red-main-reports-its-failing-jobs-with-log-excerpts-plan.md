---
title: "A red main reports its failing jobs with log excerpts"
type: feature
ticket: '11'
created: '2026-11-30'
status: built
baseline_revision: '2f5fa8530584462333f03384f9f18bc0a5afa38e'
route: full
route_source: auto
risk: medium
review: none
review_source: pinned
lenses_ran: []
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

**Problem:** When main's CI goes red the orchestrator sees only a gate refusal, not which run, jobs and tests failed or why.

**Approach:** After each detail poll, read the same `main_ci` run the gate reads; for a red run open one item naming the run, failing jobs, tests and three-line excerpts, keep each failing job's log, and serve the logs through a `ci_log` tool.

## Boundaries & Constraints

**Always:** Build on epic 4: the run is `main_ci`'s newest usable completed run, a failing job proven a flake by `merge_flakes` is not reported, tests come from the check evidence already kept for the run's head. Report each run once; never reopen an acknowledged item.

**Never:** Add a second verdict beside the gate's, fetch logs unauthenticated from an unlisted host, or keep more than the last 256 KiB of a log.

</frozen-after-approval>

## Code Map

- `src/plotroom/core/main_red.py` -- `report_red_main`, `MAIN_RED` item and `core.main_red_reported` event, excerpts
- `src/plotroom/adapters/github/details.py` -- `_report_red_main` runs after the merge-commit backfill in `poll`
- `src/plotroom/adapters/github/job_logs.py`, `read.py` (`job_log_location`), `junit.py` (`download_tail`, host allowlist hook)
- `src/plotroom/core/ledger.py`, `snapshot.py`, `adapters/mcp/server.py` -- `read_job_log`, `render_job_log`, `ci_log` tool
- `tests/test_main_red.py`, `tests/test_transport_contract.py`

## Tasks & Acceptance

**Execution:**
- [x] Reporting core, poller step, log reader, `ci_log` tool, catalog registration
- [x] Tests for the Verify line and the edge cases below

**Acceptance Criteria:**
- Given a red run on main, when the poller runs, then one item names the run, jobs, tests and a three-line excerpt each, and `ci_log` pages the full log.
- Given the same run on a second poll, then no event or item changes and the log is not read again.
- Given a later green run, a cancelled newest run, or only proven flakes, then no item is open.

## Implementation Notes

The item is state-backed and keyed by `run/attempt`, so a log that arrives after the first poll updates the open item. A job with no test evidence shows the last three log lines. Logs are kept as `job_logs` resources (one per job id) and are not pruned.

## Verification

**Commands:**
- `uv run pytest -q tests/test_main_red.py tests/test_transport_contract.py tests/test_github_details.py tests/test_merge_flakes.py` -- expected: pass
