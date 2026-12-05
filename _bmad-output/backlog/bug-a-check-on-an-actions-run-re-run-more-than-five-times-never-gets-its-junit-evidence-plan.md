---
title: 'A check on an Actions run re-run more than five times never gets its JUnit evidence'
type: bugfix
ticket: '29'
created: '2026-12-04'
status: built
baseline_revision: '8d437e7f37107187400a94e00082d841554cd652'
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

**Problem:** `JUnitReader.evidence` finds a check's job by listing the jobs of every attempt of its run and refuses runs above `MAX_ATTEMPTS` (5); `ci.py` treats that refusal as temporary, so such a check is re-read and warned about forever and never gets JUnit evidence.

**Approach:** Read the check's own job directly (`GET /actions/jobs/{check id}`: an Actions job's id is its check run's id, confirmed by a real read, and the job reports its own `run_attempt`), then list only that attempt's jobs. Failures a later read cannot change raise a dedicated final error that `ci.py` keeps as a final JUnit state with its cause, never re-read.

## Boundaries & Constraints

**Always:** keep every existing verification (repository, head, foreign head returns None, job id/run/head/status/conclusion, a unique job name within its attempt, artifact name, size, expiry, run context and digest). Requests per check stay bounded and independent of the attempt count. A final state is logged once per check. Temporary failures (GitHub unavailable, rate-limited, timeouts, inconsistent reads) keep today's retry limits. The final state counts as unresolved JUnit for flake judgment, exactly like `unavailable`.

**Never:** scan every attempt; class a failure final when a later read could plausibly change it (permissions, 5xx, eventual consistency, signed download origin, digest mismatch, ambiguous artifacts); skip `ignore_checks` (out of scope); add a migration.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Many attempts | run at attempt 6 or 50, check's job in an earlier or the latest attempt with an artifact | evidence read; same request list for 6 and 50, one `/attempts/N/jobs` listing | none |
| Not a job | job endpoint 404 for a `github-actions` check | final state, cause kept | logged once, no re-read |
| Carried-over job | job reports attempt N but is not in attempt N's list, or reports N and has no artifact | final state, or verified miss | never `unavailable` |
| Immutable refusal | expired or oversized artifact; duplicate/empty job name; attempt over `MAX_JOBS`; run or job identity contradicts the check; digest-verified report that is not valid JUnit | final state | logged once, no re-read |
| Temporary | 5xx, timeout, malformed provider data | `unavailable`, re-read after `JUNIT_UNAVAILABLE_REFRESHES` | as today |
| Merged PR | head's checks only in final state | merged mark not held | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/junit.py` -- `JUnitReader`: drop `MAX_ATTEMPTS` and the all-attempt scan in `_job`; add `_job_by_check` via `self.api.get(client, token, f"/actions/jobs/{id}")`; keep `_jobs(run, attempt)` cache, `_check_id`, `MAX_JOBS`; split expired/size out of the artifact metadata raise. Add `JUnitFinal(JUnitEvidenceError)`.
- `src/plotroom/adapters/github/junit_xml.py` -- `JUnitEvidenceError(ValueError)`; `junit_evidence` errors on digest-verified bytes are wrapped final in `evidence`.
- `src/plotroom/adapters/github/read.py` -- `GitHubNotFound(GitHubHTTPError)` raised on 404; `get()` for single reads.
- `src/plotroom/adapters/github/ci.py` -- `_read_junit`: short-circuit a cached `unreadable` state (same fields, completed_at, app_id, suite_id) before `budget.claim()`; catch `JUnitFinal` before the generic `except`, `_say_failure` then `_unverified_junit(state="unreadable")`, no `junit_unavailable_remaining`.
- `src/plotroom/core/merge_flakes.py` -- `_junit_unresolved`: add `unreadable`.
- `src/plotroom/adapters/github/details.py` -- `_held_merged_mark`: leave the tuple as is (final state must not hold).
- `tests/test_github_junit.py` -- `JUnitFixture`: job ids equal check ids; serve `/actions/jobs/{id}`; new faults.
- `tests/test_merged_junit_reads.py`, `tests/test_merge_flakes.py` -- final state is not held; flake judgment unchanged.

## Tasks & Acceptance

**Execution:**
- [x] `src/plotroom/adapters/github/junit.py` -- direct job read, own-attempt listing, `JUnitFinal` at the immutable sites -- AC1, AC2, AC3
- [x] `src/plotroom/adapters/github/ci.py` -- final state kept, not re-read, logged once -- AC3, AC4
- [x] `src/plotroom/core/merge_flakes.py` -- final state is unresolved for flakes -- safety
- [x] `tests/test_github_junit.py` -- fixture update; AC1/AC2 test at attempts 6 and 50 with early and latest job; AC3 test per final cause; carried-over shapes; AC4 regression -- tests
- [x] `tests/test_merged_junit_reads.py`, `tests/test_merge_flakes.py` -- final state not held; flake parity with `unavailable`

**Acceptance Criteria:**
- Given a run with more than five attempts whose check's own attempt uploaded the artifact, when JUnit is read, then the check gets evidence with today's verification.
- Given runs at attempts 6 and 50, when one check is read, then both make the same requests.
- Given a final cause, when later polls see the check, then the state stays `unreadable` with its cause, no request is made, and one warning is logged.
- Given a temporary failure, when later polls see the check, then it is re-read after `JUNIT_UNAVAILABLE_REFRESHES`.

## Implementation Notes

- Final (`JUnitFinal`): 404 on `/actions/jobs/{check id}`; the job's id, check link, run or head contradicting the check; the run's head contradicting the check; the job missing from its own attempt's complete list; an empty or duplicate name in that attempt; an attempt over `MAX_JOBS`; an expired or oversized artifact (raised only after the rest of the artifact metadata verified); `junit_evidence` failing on digest-verified bytes (its own message kept; a decode error gets a fixed message).
- Temporary (unchanged): `_run` attribution, a repository or head-repository name mismatch (a rename can change it), malformed check links, duplicate job ids, a job status or conclusion that disagrees with the check, a job attempt above the run's, a listed row that disagrees with the direct read, every other artifact, digest, origin and download refusal.
- `ci.py` short-circuits a cached `unreadable` state on same fields, `completed_at`, `app_id` and `suite_id` before `budget.claim()`, keeps the cause and logs nothing. A changed identity is read again.
- Known gap, outside the Code Map: in `fetch_checks`, a check whose metadata is briefly incomplete (`not can_read`) is set to `unavailable` even when its cached state is `unreadable`; once the metadata returns it is read and logged once more, then final again.

## Plan Change Log

## Review Triage Log

Pass 1 (quick lens): high 0, medium 0, low 4, false 0, maybe-false 0. Two entries patched, two deferred.

| # | Finding | Verdict | Route | Evidence |
|---|---------|---------|-------|----------|
| 1 | A passed recovery check in the final state re-reads its annotations each poll when `annotations_count > 0` and it has no pass notices | low | defer | Real: `_unverified_junit` drops an empty pass set, so `fetch_checks` cannot reuse cached annotations. This is the same as today's `unavailable` and `deferred` states. It costs one annotations request, never a JUnit lookup. |
| 2 | `unreadable` is lost for a poll on which the check skips `_read_junit` (a transient annotations failure, or a passed check leaving recovery), so it is read and logged once more | low | defer | Real: `details` is rebuilt each poll, and only `_read_junit` carries the state forward. Each such event costs one extra lookup and one extra log line, not an unbounded loop. Today's `junit_unavailable_remaining` has the same pattern. Grouped with 3. |
| 3 | The `not can_read` branch overwrites `unreadable` with `unavailable` | low | defer | Same root cause as 2, and already recorded in Implementation Notes. |
| 4 | No fault covers an empty job name or a direct job whose check link names another check | low | patch | Real: neither final branch was exercised. Faults `empty_name` and `wrong_job_link` were added. |
| 5 | No fault covers a job attempt above the run's, or a listed name that differs from the direct read | low | patch | Real: neither temporary branch was exercised. Faults `future_attempt` and `listed_name_differs` were added. |

Pass 2 (Kody on PR 394): seven inline findings. Five fixed, two declined.

| # | Finding | Verdict | Route | Evidence |
|---|---------|---------|-------|----------|
| K1 | Incomplete metadata on one poll replaces `unreadable` with `unavailable` | low | patch | This is pass-1 finding 2 again. It is now fixed: a final cause is kept in `junit_final` and carried forward for the same check by `_carry_final_junit`, so a skipped or metadata-short poll keeps it. |
| K2 | A 404 from the job endpoint is final although it is ambiguous | false | declined | The run was just read with the same token, so actions read access is proven. The check is completed, so creation lag is ruled out. Actions that create check runs through the API produce `github-actions` checks that are not jobs. Retrying those forever is the waste this ticket removes. |
| K3 | A job missing from its own attempt's list is final | medium | patch | Now temporary. The direct read found the job, so a lagging listing could catch up, and a wrong temporary class only costs requests. |
| K4 | The listed row's status and conclusion are not compared with the direct read | low | patch | Now compared, and a mismatch is temporary. |
| K5 | Repeated job ids from overlapping pages can trip the final job limit | low | patch | Duplicates are now refused as rows arrive, before the limit is checked. |
| K6 | A null run head becomes final | low | patch | The value is now read with `string()`, so a malformed value is temporary. |
| K7 | Single-attempt runs make one extra request per check | low | declined | It adds one request per check, bounded and attempt-independent. A listing-only path for one-attempt runs would add a second attribution path and its own verification. |

## Design Notes

A wrong final class loses one check's evidence for good; a wrong temporary class only costs requests. So the final set is narrow and each member rests on immutable data (artifacts and completed attempts do not change; job lists only grow). Detecting one check id in several attempts needed the full scan and is dropped: the direct read names exactly one job.

## Verification

**Commands:**
- `uv run pytest -n auto` -- expected: all pass
- `uv run ruff check src tests && uv run ruff format --check src tests` -- expected: clean
- `uv run pyright` -- expected: 0 errors
- `uv run python tests/depcheck.py` -- expected: clean
- `uv run pytest tests/test_github_junit.py tests/test_merged_junit_reads.py tests/test_merge_flakes.py` -- expected: all pass, including the new tests
