---
title: 'Recently merged PRs wait a long time for their merge commit (#272)'
type: bugfix
ticket: '21'
created: '2026-11-30'
status: built
baseline_revision: '6fb40ebd664ac12a5313bdb85793d5096168b22e'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The merge-commit backfill reads at most two merged PRs per detail pass, picks the oldest first, and retries a PR whose read fails forever. On a repository with many merged PRs missing a merge commit, the newest merged PR can show merged without one for hours.

**Approach:** Read never-attempted PRs first, newest first, then retry failed ones least-recently-attempted first. After a bounded number of attempts without a merge commit, record an end state on the PR's attempt cursor and stop selecting it, so the rest drain.

## Boundaries & Constraints

**Always:** Keep the per-pass read count (`MAX_MERGE_SHA_READS`) and the per-read timeout. A rate limit still stops the pass and records the attempt. An end state is recorded in the existing `github_fetch_cursors` row for the PR (no new table, no migration). A PR whose `updated_at` or version later changes becomes eligible again. Log the end state once, without any provider payload.

**Never:** Change how a found merge commit is validated or applied. Make the attempt bound depend on wall-clock time. Surface the end state anywhere beyond the cursor and one log line.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Newest first | 50 merged PRs missing a merge commit, none attempted | The first pass reads the two newest (by `updated_at`, then number) | None |
| Failing read | One PR's read fails every time | Attempted up to `MAX_MERGE_SHA_ATTEMPTS`, then gets the end state and is no longer returned; others drain | Warning logged once at the end state |
| Retries after fresh | Some PRs failed once, others never attempted | Never-attempted first; then failed ones, least recently attempted first | None |
| Found | A read returns a valid merge commit | Applied as before; no end state | None |
| Changed after end state | An exhausted PR's `updated_at` changes | Selected again with a fresh attempt count | None |
| Rate limit | A read is rate limited | Attempt recorded, pass stops | Existing rate-limit handling |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/store_sqlite/github_sql.py:237-246` -- `PENDING_MERGE_SHAS`: currently `ORDER BY MIN(COALESCE(attempt.as_of, pr.updated_at), :as_of), generation, number`. Rewrite ordering (never-attempted first by `updated_at DESC, number DESC`, then `attempt.as_of, generation, number`) and exclude rows whose attempt watermark is an end-state marker matching the PR's current `updated_at:version`.
- `src/plotroom/core/github.py:102-125` -- `apply_merge_sha_backfill`: bumps the attempt cursor (watermark `""`, `generation` = attempts). Add `MAX_MERGE_SHA_ATTEMPTS` (5) and write the end-state watermark (for example `exhausted:<updated_at>:<version>`) when the new generation reaches it and no valid sha was found. Also export what the details poller needs to log once.
- `src/plotroom/adapters/github/details.py:102,300-330` -- `_backfill_merge_shas`: uses the query and calls `apply_merge_sha_backfill`; log the end state once (no payload), reading the outcome from the apply result (return a bool) or by comparing attempts.
- `src/plotroom/adapters/store_sqlite/store.py:549`, `core/ledger.py:799` -- pass-through; change only if the signature changes.
- `tests/test_merge_sha_backfill.py` -- harness (`running`, `opened`, `merged`, fixture client) and existing cases `test_failed_read_can_recover_next_cycle`, `test_bounded_attempts_rotate_across_restart_and_honor_cooldown`: read them first; keep each assertion that still describes intended behavior, and change an old assertion only where the new ordering or the bound is the deliberate difference, noting why in Implementation Notes.

## Tasks & Acceptance

**Execution:**
- [x] `store_sqlite/github_sql.py` -- new ordering and end-state exclusion in `PENDING_MERGE_SHAS` -- newest first, exhausted rows leave the queue
- [x] `core/github.py` -- `MAX_MERGE_SHA_ATTEMPTS` and the end-state watermark in `apply_merge_sha_backfill` -- bounded retries with a recorded end state
- [x] `adapters/github/details.py` -- log the end state once, no payload -- operator sees why a PR stopped
- [x] `tests/test_merge_sha_backfill.py` -- one test per matrix row, using the existing fixture harness -- proves each behavior

**Acceptance Criteria:**
- Given many merged PRs missing merge commits, when one detail pass runs, then the newest PR has its merge commit filled.
- Given a PR whose read always fails, when passes repeat, then after the bounded attempts its cursor holds the end state and the remaining PRs are all filled in later passes.
- Given the daemon restarts, when passes continue, then attempt counts and end states persist.

## Implementation Notes

- `test_bounded_attempts_rotate_across_restart_and_honor_cooldown`: the first pass now reads PRs 5 and 4 (newest first) instead of 1 and 2. This is the deliberate ordering change; every other assertion is unchanged.
- A rate-limited read is recorded as an attempt but cannot write the end state (`exhaust=False`): a rate limit says nothing about the PR. It still counts toward the bound, so the next conclusive failure at or past the bound ends the retries.
- Only failures that say something about the PR may write the end state. A rate limit, a refusal (401/403), an HTTP 5xx, a transport error and a timeout describe the credential, the network or an outage, so each records the attempt with `exhaust=False` and leaves the PR selectable. A new `GitHubServerError(GitHubUnavailable)` is raised by `read.py` `_read` for status >= 500 (message unchanged) so the poller can tell an outage from a PR-specific failure; without it, a temporary 5xx outage could permanently end retries for an unchanged merged PR. 404, other 4xx, invalid JSON, GraphQL errors and "no merge commit" results stay conclusive. The end-state log line carries no attempt count, because rate-limited and legacy attempts make the constant misleading.
- HTTP-200 GraphQL errors that carry an authorization failure (`type` FORBIDDEN or UNAUTHORIZED, or a message saying the resource is not accessible, "not accessible by" or forbidden) make `pull_merge_sha` raise `GitHubRefused(403, "/graphql")`, so they take the same `exhaust=False` path as a REST refusal: repeated permission refusals cannot end the retries for a revision, and granting access later resumes the backfill. Rate-limit errors are matched first, and every other GraphQL error still returns `None` and counts as conclusive.
- `tests/fakes.py` `MemoryStore.github_pending_merge_shas` mirrors the new ordering and exclusion so the in-memory store matches SQLite. The `as_of` argument stays in the signature (store port, ledger) but the query no longer uses it.

## Plan Change Log

## Review Triage Log

Quick lens, pass 1: 3 findings.

| Verdict | Route | Finding and action |
|---|---|---|
| medium | patch | a refusal, transport error or timeout counted toward the bound and could end a PR's retries during an outage; they now record the attempt but cannot write the end state, with a test |
| low | patch | the end-state log line printed the constant bound as the count; the number is gone from the message |
| low | none | legacy cursors with five or more attempts end after one more plain failure; accepted, since those are the PRs the bug describes |

## Design Notes

Attempt count is the existing cursor `generation`; the end-state marker rides the existing `watermark` field, so no migration is needed. Pending-queue ordering sketch: `ORDER BY (attempt.generation IS NULL) DESC, CASE WHEN attempt.generation IS NULL THEN pr.updated_at END DESC, attempt.as_of, attempt.generation, pr.number DESC`.

## Verification

**Commands:**
- `uv run pytest tests/test_merge_sha_backfill.py tests/test_github_details.py` -- expected: all pass
- `uv run ruff check src tests && uv run pyright` -- expected: clean
