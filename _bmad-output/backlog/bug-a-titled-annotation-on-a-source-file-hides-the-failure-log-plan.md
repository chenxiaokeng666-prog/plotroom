---
title: 'Count only real tests among failure annotations'
type: bugfix
ticket: 'bug-a-titled-annotation-on-a-source-file-hides-the-failure-log'
created: '2026-12-02'
status: built
baseline_revision: 'a7a69c48bf0bf6fb4db6fcf8d9c8ec429eb34020'
route: oneshot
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

**Problem:** The GitHub adapter stores any failure annotation's title as `test_id`, so a titled lint annotation on a source file (`::error title=ruff (F401),file=src/x.py`) is read as a failing test. `main_red` then skips the job's log excerpt and the failing tests parsed from the log. `main_red` and the flake rules read the same title, so narrowing one alone would make them disagree.

**Approach:** One classifier in `core/merge_flakes.py`, used by both. A failure annotation is a *test* when its title is test-id shaped (`::`, ` > `, ` › `: pytest and JUnit ids, vitest and jest full names) or the same path and title are confirmed by a source that names tests (a pass notice or JUnit for both readers; a failing test parsed from the job log for `main_red`). It is *unconfirmed* when it has a title nothing confirms, and *not a test* when it has none or sits on the workflow itself. `main_red` lists tests only for the first kind and notes for the others, and shows the log excerpt and logged tests unless every annotation is a test. The flake rules keep opening every candidate they open today and record whether the identity was a test or unconfirmed. Decision by the coordinator, 2026-12-02.

</frozen-after-approval>

## Implementation Notes

Oneshot: a small classifier, two call sites, and tests. The poller keeps logs only for red-main
jobs, so the flake rules cannot read a log and the log is one more confirming source, not the
definition. Real reporter shapes were read from source: the pytest and jest GitHub reporters emit
no title; vitest titles `suite > test` on the nearest stack frame, often a source file; ruff's
GitHub format titles `ruff (F401)` on a source file.

## Review Triage Log

- medium, fixed: log confirmation compared the title only; it now also needs the annotation's file to start the log's test id.
- medium, fixed: a non-test annotation with an empty message could leave the log hidden; any non-exit-status non-test annotation now keeps it.
- medium, documented: a rule title holding `::` or ` > ` (`clippy::needless_return`) reads as a test; the shape rule is a heuristic and the docs say so.
- medium, deferred to READY: `ci.py` still skips the JUnit lookup when a failed check has any titled annotation (`has_test_identity`), so a lint-only check is not matched against JUnit. Unchanged to keep fixtures and the JUnit budget as they are.
- low, documented: a candidate's `test_identity` is recorded when it opens and not updated.
- false/low: pass notices confirm for the flake rules only, `main_red` has none; docs now say so. The cap of logged test ids is minor.

## Verification

**Commands:**
- `uv run pytest tests/test_main_red.py tests/test_merge_flakes.py tests/test_actions_log_failure.py tests/test_github_junit.py` -- expected: pass
- `uv run pytest` -- expected: pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright` -- expected: clean
