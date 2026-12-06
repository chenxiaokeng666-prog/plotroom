---
title: 'A re-run attempt''s JUnit lookup times out on every poll under real latency'
type: bugfix
ticket: '29'
created: '2026-12-05'
status: built
baseline_revision: 'd68f1a7ddde47838ca42d78c805cbb4a4583e090'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** On 0.4.3, none of the 93 formerly over-limit checks in a live trial reached evidence or a final state: all were `retry_deferred`, and the lookups that ran failed with `TimeoutError`. `ci.py` runs the whole `reader.evidence` call under one `asyncio.timeout(min(seconds_left, 4.0))`. A re-run attempt's job list alone takes 3.4–4.7 s, a whole lookup takes 4.8–6.3 s, and `JUnitReader.jobs` lives for one poll, so each poll starts over.

**Approach:** Use both directions; neither works alone.
- Bound each read, not the lookup. Each read has its own `STEP_SECONDS` (6 s), and a lookup may use all of the poll's remaining budget (8 s, unchanged).
- Keep each check's verified job (run, attempt, name) across polls, once it is verified from a finished attempt. A later lookup skips the job read and the job list.
- Attribute other checks listed in the same finished attempt from the job list already read, at no request cost.

## Boundaries & Constraints

**Always:**
- Criterion 2: requests per check stay bounded and do not grow with the attempt count. Stored steps only remove requests.
- Keep every existing verification. A stored job still needs a run read that re-checks run id, head and repository.
- Store a job only from a finished attempt (an earlier attempt, or a completed run), because a live attempt's list can still grow.
- A lookup cut off by the poll's budget keeps what it verified and waits quietly (`retry_deferred`).
- A lookup that had the whole poll and kept nothing is a failure with a cause and a cooldown.
- A read over its own bound is a failure.
- Add a test that fails before the fix: a slow attempt job list that exceeds one lookup's cap resolves over later polls.

**Never:**
- Raise the per-poll budget.
- Scan every attempt.
- Attribute a sibling from a row that does not carry its own `run_attempt`.
- Lose a stored job on a poll that skips the lookup.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Slow list | list 0.7 s, artifacts 0.9 s, budget 1.5 s | poll 1 keeps `junit_job` and waits; a no-lookup poll keeps it; poll 3 reads run and artifacts only, and gets evidence | no warning |
| Attempts 6 and 50 | same slow list | identical requests across all polls | none |
| Late in a poll | lookup cut before any step, budget already spent | `retry_deferred`, no cause | no warning |
| Whole poll, no step | lookup cut before any step with the full budget | `unavailable` with `TimeoutError` cause and cooldown | logged once |
| Slow read | one read over `STEP_SECONDS` with budget left | `unavailable` | logged once |
| Sibling | finished attempt list holds another pending check | sibling gets `junit_job`; next lookup reads run and artifacts only | none |
| Unproven sibling | row without its own `run_attempt`, or a live attempt | no `junit_job` | left to the direct read |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/junit.py`:
  - `STEP_SECONDS` and `_step` bound each read: run, job, each list page, artifacts, location, download.
  - `attributed` records a check's job as soon as it is verified from a finished attempt.
  - `evidence(job=...)` reuses a stored job that fits the run.
  - `known_job` attributes a sibling from a held list.
  - `_finished` and `_stored_job` are new helpers.
- `src/plotroom/adapters/github/ci.py`:
  - `JUnitBudget.claim` returns all the time left, and `unspent` says whether the poll's time is untouched. `MAX_JUNIT_LOOKUP_SECONDS` is removed.
  - `_carry_junit_job` runs beside `_carry_final_junit`.
  - `_read_junit` passes the stored job, saves `reader.attributed` in a `finally`, and tells a budget cut (`scope.expired()`) from a read's own timeout.
  - After the loop, sibling checks get `known_job`.
- `docs/features.md`: per-read bounds and kept jobs.
- `tests/test_github_junit.py`: the slow list, cut handling and sibling attribution tests; the `listed_without_attempt` fault; evidence stubs accept `job`.

## Tasks & Acceptance

**Execution:**
- [x] `junit.py`: per-read bounds, stored job reuse, sibling attribution
- [x] `ci.py`: budget, carry, cut handling, sibling stamping
- [x] `docs/features.md`
- [x] tests

**Acceptance Criteria:**
- Given a re-run attempt whose job list outlasts the old lookup cap, when later polls run, then the check reaches evidence, and the resolving poll reads neither the job nor the list.
- Given runs at attempts 6 and 50, when the same polls run, then the requests are identical.
- Given a lookup cut by the poll's budget, then it keeps its verified job and waits quietly only if it started late or kept a new step; otherwise it is a failure with a cause.
- Given a finished attempt's list already read, when another check of that attempt is pending, then it is attributed without a request, unless its row lacks its own attempt or the attempt is live.

## Design Notes

- **Why not one direction alone.** The list alone can outlast a 4 s whole-lookup cap, so storing steps cannot help under that cap. Bounding only the reads resolves about one re-run check per poll, and a cut lookup loses everything it read.
- **The step bound.** 6 s is under the 8 s budget, so the first lookup of a poll always gets a full bound for its first read.
- **Silent waits.** The "whole poll" rule keeps a read that never fits from waiting silently forever. Every poll's first lookup has the whole budget, and visit order plus head rotation bring each waiting check to the front.
- **Expected drain rate.** About one new re-run attempt list per poll, then about one second per check (run, artifacts, location, download).

## Verification

**Commands:**
- `uv run pytest -n auto` -- expected: all pass
- `uv run ruff check src tests && uv run ruff format --check src tests` -- expected: clean
- `uv run pyright` -- expected: 0 errors
- `uv run python tests/depcheck.py` -- expected: clean

## Review Triage Log

Pass 1 (quick lens): high 0, medium 1, low 4, false 0, maybe-false 0. All five patched.

| # | Finding | Verdict | Route | Evidence |
|---|---------|---------|-------|----------|
| 1 | The sibling stamp gives a job to a check whose own direct read was just refused (for example `listed_name_differs`). Once its cooldown ends, the stored job skips that read and can end as a final `no_report` | medium | patch | Real: `read` held every visited check, and `known_job` compares no direct read. `_sibling_job` now skips any check with a standing `junit_failure`. Test case `listed_name_differs` added. |
| 2 | A sibling reached later in the same poll still makes its own job read | low | patch | Real: the stamp ran only after the loop. `_read_junit` now tries `_sibling_job` first. Test case `same_poll` asserts that `/actions/jobs/103` is not read. |
| 3 | "Each page is one read" is wrong: `verify_boundaries` re-reads the page before for pages 2 and up | low | patch | Comment corrected. |
| 4 | The docs claim every cut picks up at the artifact | low | patch | Reworded: only after a job is verified in a finished attempt. |
| 5 | The slow-list test's poll-3 headroom was thin under `-n auto` | low | patch | Poll 3 now has an 8 s budget and the step bound is 2 s, so every timed condition has 0.8 s or more. |

Pass 2 (Kody on PR 403): four inline findings. Three fixed, one declined.

| # | Finding | Verdict | Route | Evidence |
|---|---------|---------|-------|----------|
| K1 | Once a refused check's cooldown ends, a sibling list can stand in for its direct read | medium | patch | Real: `details` has no `junit_failure` before the retry, only `cached.details` does. `_sibling_job` now consults the cached cause too. Test `test_a_refused_read_is_not_replaced_by_a_list_after_its_cooldown` added. |
| K2 | A poll with neither suite nor completion carries `junit_job` but not its identity, so the next poll drops it | low | patch | Real: it cost a repeated job read and list. The carry now saves `junit_prior_identity`, as `no_report` does. Test `test_a_kept_job_outlasts_a_poll_without_the_suite_or_completion` added. |
| K3 | A later page and its boundary re-read share one step bound | low | patch | Real for lists over 100 jobs. That advance now gets two bounds. |
| K4 | Sibling attribution scans cached rows for each check | false | declined | It is bounded: at most 300 rows per attempt list, a few lists per head, and about 50 checks. That is a few thousand comparisons in memory, which is nothing next to one request. An index would add state for no measurable gain. |
