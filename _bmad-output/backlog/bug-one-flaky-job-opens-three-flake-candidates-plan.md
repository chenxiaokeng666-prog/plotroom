---
title: One flaky job opens three flake candidates
type: bugfix
ticket: 30
created: 2026-12-05
status: built
baseline_revision: 3b260fb54c3fe7c932c1c252766eabe2005d0c52
route: oneshot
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

**Problem:** A carried GitHub Actions job and a roll-up of a failed shard can each open a second same-head flake candidate for one execution.

**Approach:** Use Actions job data already fetched during the check poll to recognize carried executions. Suppress a check-level candidate for an identifiable roll-up when its run attempt contains an earlier failed job with its own candidate. Retain independent failures and keep main recovery proof per check. Add regression tests, document the behavior, and explain the signals in the PR.

</frozen-after-approval>

## Implementation Notes

The one-shot route covers one low-risk change to candidate derivation and the metadata it consumes. The existing bounded JUnit reads offer run-attempt, runner, timing, and step data. GitHub job lists do not expose dependency edges, so a generic exit and a sibling failure alone are ambiguous.

The check-list writer evaluates the candidate set together before recording it. The main-history writer uses its same-head pairs for per-check proof. Five test cases failed on the original code and now pass, and a mocked GitHub check refresh covers the combined case and request counts.

## Plan Change Log

## Review Triage Log

One quick pass, four findings verified and patched.

- Patched step metadata gaps. Run, job name, start, completion, and runner identify the execution. The candidate still deduplicates when optional step fields are absent.
- Patched false roll-up detection on an aggregate job whose setup step failed. A known failed step takes precedence over the job name.
- Patched late attribution. The already recorded candidate ID takes precedence when matching executions become visible on a later poll.
- Patched case-sensitive check links. The metadata join now follows the JUnit reader's case-insensitive attribution, exercised with a differently cased URL.

Kody review, four findings verified and patched.

- Recover Actions attribution from the durable failure history after an incomplete refresh.
- Require a candidate for every possible failed predecessor in the attempt job list. An unrelated candidate cannot cover a different failed prerequisite.
- Select the carried copy with named test evidence when opening a new candidate. Keep the existing check identity when a candidate was already recorded.
- Group proposals by failure and test before reading or appending flake events, so repeated passes do not repeat candidate lookups.

## Verification

- `uv run pytest -n auto` — all tests pass, including carried executions, roll-ups, and distinct failures.
- `uv run ruff check src tests` and `uv run ruff format --check src tests` — lint and formatting pass.
- `uv run pyright` and `uv run python tests/depcheck.py` — type and dependency checks pass.
