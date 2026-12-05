---
title: 'A roll-up job whose failed step has another name is not seen as a roll-up'
type: bugfix
ticket: '35'
created: '2026-12-05'
status: built
baseline_revision: 'ddc94ca9bd0cdb15da81da37799dde42e390086d'
route: oneshot
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `checks_dependencies` is True only when every failed step has one of three fixed names, and any other known step makes it False, which also stops the job-name fallback (`CI checks`, `roll-up`, `rollup`). A roll-up whose one step is named anything else is never a roll-up.

**Approach:** Classify the job by its step list instead of three names, in one core function both `ci.py` and the tests use. True: every failed step has one of the fixed names, or the job ran exactly one step of its own besides GitHub's own steps (`Set up job`, `Complete job`, container setup and stop, `Post ...`) and that step failed. False: one of GitHub's own steps failed (a setup failure is never hidden by a name). Otherwise None: the steps do not settle it and the job name decides, as when no step is known. A job that checks out code and runs tests has two steps of its own, so it keeps its own candidate. Rows a 0.4.4 poll stored with False keep today's meaning. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

</frozen-after-approval>

## Implementation Notes

Oneshot: about 40 lines of source in two files, plus tests and docs.

- `job_checks_dependencies` in `src/plotroom/core/merge_flakes.py` classifies the steps; `ci.py` calls it. The names live in `ROLLUP_STEP_NAMES` and `ROLLUP_JOB_NAMES`.
- Chosen fix: recognition by step shape, no repository setting (a setting would touch the config that #405 is changing).
- Before the fix, on unchanged source: the `ONE_STEP` and `("CI checks", OWN_WORK)` cases of `test_existing_junit_job_lists_supply_same_head_deduplication` gave `[101, 108]` instead of `[101]`. The AC3 cases pass before and after.

## Review Triage Log

One quick lens. high 0, medium 3, low 1, false 0.

- medium, patched: a workflow step named "Post ..." counted as GitHub's (a failed "Post status" gave False and hid the name; a passing "Post results" after "Run tests" made a roll-up). `Pre X` and `Post X` are GitHub's only when the job has a step `X` after or before them; table cases in `test_a_roll_up_is_told_by_its_steps`.
- medium, patched: a one-step job that really failed on its own counted as a roll-up and left `sources`, so a true roll-up after it opened a second candidate (the #396 duplicate). A roll-up with no failed predecessor now accounts for itself; `test_a_one_step_job_that_fails_on_its_own_accounts_for_its_roll_up`. The remaining limit, a one-step job that starts after another failed job finished, is documented.
- medium, patched: the docs said a job that checks out code keeps its candidate, but a job named `CI checks` does not; reworded.
- low, patched: `is_rollup_job`'s docstring gave False one meaning; it now names the 0.4.4 rows too. The open pre-upgrade candidate is not retired by anything; no criterion asks for it, and the READY report says so.

## Verification

**Commands:**
- `uv run pytest -q tests/test_merge_flakes.py tests/test_github_junit.py` -- expected: pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright` -- expected: clean
