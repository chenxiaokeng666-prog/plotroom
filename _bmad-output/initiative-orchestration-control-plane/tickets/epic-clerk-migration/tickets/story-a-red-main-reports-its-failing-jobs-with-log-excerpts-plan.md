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
review: quick
review_source: pinned
lenses_ran: [quick]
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

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the coordinator's lane.

- medium, patched: an open item stayed open when its failures were later proven flakes (verdict none). `report_red_main` now clears on green and none; `test_an_open_item_clears_when_its_only_failures_are_later_proven_flakes`.
- medium, patched: `ci_log` could not page a single line wider than a page. Lines are now paged in 1000-character segments; `test_a_line_wider_than_a_page_is_paged_in_segments_and_read_back_whole`.
- seen during build, patched: the run now comes from `determine_main_verdict` (new `MainVerdict.run`), so startup failures, the window, freshness and flake fall-through match the gate; log reads share a quarter of `max_age` per poll and stop after three tries per job.
- Kody review, patched: a rate-limited log read no longer holds back the report (it is published first, then the limit is raised); a run reports again after Plotroom itself cleared its item (an episode count, `core.main_red_cleared`); log segments are sized from the budget so every page fits and the whole log reads back.
- Copilot review, patched: acknowledging a state-backed item snoozes it, so the "acknowledged" guard now skips any report whose item is not open; later log or test evidence no longer reopens it.
