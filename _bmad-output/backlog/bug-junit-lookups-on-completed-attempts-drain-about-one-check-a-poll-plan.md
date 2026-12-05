---
title: 'JUnit lookups on completed attempts drain about one check a poll'
type: bugfix
ticket: '42'
created: '2026-12-05'
status: built
baseline_revision: '4bf1427f23a083680629a85be71e55fe3f257023'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Every JUnit lookup of a poll shares 8 lookups and 8 s, each lookup reads its own job and its attempt's list (about 6 s for a late attempt, at the per-read bound), nothing a timed-out read verified is kept, and finished lists live one poll. In a trial about 600 checks on completed attempts drained at one or two a poll, and merged PRs leave the poll after 30 passes with reads open and nothing said.

**Approach:** Share work per run and charge the budget per request. A completed run's artifacts are listed once a poll; a run with no reserved report answers `no_report` for all its checks without reading their jobs. Elsewhere a check's own job is read directly; the attempt list is read for a failed job (its dedupe and roll-up evidence) and for a passed job only when an artifact has its name (uniqueness). The detail poller keeps finished attempts' lists and completed jobs' reads across polls (bounded); a lookup spends one of the 8 only at its first request. A merged PR leaving with reads open gives them a final state that proves nothing, with a cause, and logs once. A poll logs one line counting cut-off and deferred lookups. Approval: mgd43b, "In 415 anyways".

## Boundaries & Constraints

**Always:** GitHub requests per poll stay bounded (8 charged lookups, each a bounded set of reads; 8 s). Only what cannot change is kept across polls; the run row is read fresh each poll. `no_report` is earned only when the check's attempt has ended; the run-wide answer only when the run is completed.

**Never:** Write a direct read into `junit_job` (it means verified in the attempt's list). One log line per check per poll.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Backlog | 31 completed runs, 19 failed checks each, no reports | all `no_report` in 4 polls; at most 16 requests a poll; no job or list read | none |
| Run with a report | completed run, another job's report | first failed job read and its attempt listed once; the rest attributed from the list | none |
| Across polls | same finished attempt, later readers | list and job reads not repeated | none |
| Cut off after the job read | budget ends mid-lookup | `retry_deferred`; the next poll does not read the job again | a second whole poll adding nothing is a failure |
| Budget spent | no lookup left at a first request | `deferred`, counted; one summary line | none |
| Last pass | merged PR, reads open | checks `unreadable` with "not read" cause, one warning; a head an open PR shares stays open | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/junit.py` -- `JUnitCache`; `JUnitReader` charges each request, lists a completed run's artifacts, reads the job directly (`_own_job`), lists the attempt only when needed (`_attribute`, `_listed_job`)
- `src/plotroom/adapters/github/ci.py` -- `JUnitBudget` charges per first request, counts `cut_off` and `deferred`; `fetch_checks(junit_cache=...)`; `_retain_actions_jobs` also uses direct reads
- `src/plotroom/adapters/github/details.py` -- the poller's cache, the per-poll line, `_leave_unread` at the last pass
- `docs/features.md` -- the budget, what is kept, the pass limit and the no-report limit

## Tasks & Acceptance

**Execution:**
- [x] the files above
- [x] `tests/test_junit_drain.py` (AC1 to AC3, AC5 counts), `tests/test_merged_junit_reads.py` (AC4), `tests/test_github_junit.py` (AC2 cut-off and resume, AC5 line, updated request sequences)

## Implementation Notes

- Before the change, on unchanged source: the drain test did not drain in 40 polls (per poll 9 to 12 requests, every check a job read and list), and both AC4 cases failed. The other new tests need the new cache parameter and fail on import.
- Existing tests changed where the contract changed: a completed run's artifacts are listed whole (fixture serves it); a passed job with no report costs a job read, not a list; the kept direct read makes a cut-off lookup wait once; a stub that reads nothing spends no budget.
- Drain projection (AC3), from the live latencies (run read 0.5 s, artifact list about 0.5 s, job read 0.6 s, late list 6.2 s) and a 300 s poll: a run with no report costs about 1 s and two requests, so the 8 s budget and 8 lookups take about 7 runs a poll. 28 of the 31 runs hold no report, about 4 polls. The 3 with reports cost a job read and, per attempt, one list (6.2 s, once ever), about 2 more polls each at worst. About 6 to 10 polls in all, against 30 passes with the held PRs at pass 8.

## Verification

**Commands:**
- `uv run pytest -q tests/test_junit_drain.py tests/test_merged_junit_reads.py tests/test_github_junit.py tests/test_merge_flakes.py tests/test_github_details.py tests/test_github_rate_floor.py` -- expected: pass

## Review Triage Log

One quick lens. high 0, medium 4, low 3, false 0, accepted 1.

- medium, patched: a finished attempt's list that a check contradicted stayed in the cross-poll cache, so every retry failed on the same list. It is dropped from the cache (kept for the rest of its poll, as before); `test_a_list_a_check_contradicts_is_not_kept`.
- medium, patched: no test cut a lookup off after the attempt list; `test_a_lookup_cut_off_after_the_attempt_list_resumes_at_the_artifact` (no job or list read on the next poll).
- medium, patched: no test counted a cut-off; it is asserted there and in the late case of `test_only_a_lookup_cut_off_by_the_poll_waits_quietly`.
- medium, patched: `test_budget_retries_last_check_after_its_initial_miss`'s stub read nothing, so it no longer spent the budget; it charges now.
- low, patched: with no shared cache, a kept job read counted as progress a later poll would never find; it counts only with the poller's cache (`test_without_the_pollers_cache_a_whole_poll_cut_off_is_a_failure`).
- low, patched: a merged PR still within its passes on the same head now counts as sharing it, as an open one does.
- low, patched: the plan's wording on when `no_report` is earned, and a test comment naming the wrong file.
- accepted (documented): a run with no report gives its failed checks no job evidence, so #400's dedupe and roll-up detection do not apply to them. Reading each failed job (0.6 s) or each attempt list (about 6 s) is what kept the backlog from draining; this is what 0.4.4 achieved live for those checks, and the docs say so.
